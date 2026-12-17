"""Prepare and run a fresh, self-contained Windows dashboard. Never adopt an existing database."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

from cryptography.fernet import Fernet
from dotenv import dotenv_values
from filelock import FileLock, Timeout
import pymysql

from setup_models import fetch_checked

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / 'local'
INSTANCE = LOCAL / 'instance'
ENV = ROOT / '.env'
HOST = '127.0.0.1'
DB_VERSION = '11.4.14'
DB_HOME = LOCAL / f'mariadb-{DB_VERSION}-winx64'
DB_ARCHIVE = (
    f'https://archive.mariadb.org/mariadb-{DB_VERSION}/winx64-packages/{DB_HOME.name}.zip',
    '9d9b410eb7b65f6616f29d933d76ee90cf7af4ba179a2d437e0f09f5bf6650df',
)
RELAY_ARCHIVE = (
    'https://github.com/bluenviron/mediamtx/releases/download/v1.22.1/mediamtx_v1.22.1_windows_amd64.zip',
    '6e089bab90e6bc95ac1493665935c27c6f0c317df085785f14ed704c366b80a2',
)


def download_zip(spec):
    url, digest = spec
    path = ROOT / '.cache' / 'downloads' / url.rsplit('/', 1)[-1]
    print(f'Preparing {path.name} ...', flush=True)
    fetch_checked(url, digest, path)
    return ZipFile(path)


def install_tools(core_only):
    if not DB_HOME.exists():
        with download_zip(DB_ARCHIVE) as archive, TemporaryDirectory(dir=LOCAL) as staging:
            archive.extractall(staging)
            (Path(staging) / DB_HOME.name).rename(DB_HOME)
    if not (DB_HOME / 'bin/mariadbd.exe').is_file():
        raise RuntimeError('Incomplete MariaDB tools. Preserve local/instance and check the downloaded ZIP.')
    models = ROOT / 'backend/models'
    installer = [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'backend/setup_models.py')]
    if (LOCAL / 'model-sources').is_dir():
        installer.extend(['--from-dir', str(LOCAL / 'model-sources')])
    if not (models / 'helmet/helmet.onnx').is_file() or not (ROOT / 'backend/yolov5su.pt').is_file():
        print('Installing the helmet and motorcycle models ...', flush=True)
        subprocess.run([*installer, '--without-plate'], check=True)
    if core_only:
        print('Skipping optional downloads for plate OCR and Replay Test.')
        return
    relay = LOCAL / 'camera-test'
    if not (relay / 'mediamtx.exe').is_file():
        with download_zip(RELAY_ARCHIVE) as archive, TemporaryDirectory(dir=LOCAL) as staging:
            archive.extract('mediamtx.exe', staging)
            archive.extract('LICENSE', staging)
            relay.mkdir(exist_ok=True)
            for name in ('LICENSE', 'mediamtx.exe'):
                if not (relay / name).exists():
                    (Path(staging) / name).rename(relay / name)
    if not (models / 'plate/best.pt').is_file() or not (LOCAL / 'plate-ready').exists():
        print('Installing and testing the plate detector and English OCR ...', flush=True)
        subprocess.run([*installer, '--plate-only'], check=True)
        (LOCAL / 'plate-ready').touch()


def free_port(port):
    with socket.socket() as sock:
        try:
            sock.bind((HOST, port))
        except OSError as exc:
            raise RuntimeError(f'Local port {port} is unavailable. Check for another running instance.') from exc
        return sock.getsockname()[1]


def configuration(port):
    values = {
        'DB_HOST': HOST, 'DB_PORT': str(port), 'DB_PASSWORD': secrets.token_hex(24),
        'ADMIN_PASSWORD': secrets.token_urlsafe(15), 'SECRET_KEY': secrets.token_hex(32),
        'CAMERA_CREDENTIAL_KEY': Fernet.generate_key().decode('ascii'),
    }
    lines = (ROOT / '.env.example').read_text(encoding='utf-8').splitlines()
    for index, line in enumerate(lines):
        name = line.partition('=')[0]
        if name in values:
            lines[index] = f'{name}={values.pop(name)}'
    if values:
        raise RuntimeError('Missing fields in .env.example. Check the setup template.')
    return '\n'.join(lines) + '\n'


def check_target():
    if any(key in os.environ for key in ('DB_HOST', 'DB_PORT', 'DB_PASSWORD', 'DB_NAME', 'DB_USER',
                                         'FLASK_HOST', 'ADMIN_USERNAME', 'ADMIN_PASSWORD', 'SECRET_KEY',
                                         'CAMERA_CREDENTIAL_KEY')):
        raise RuntimeError('Use a clean terminal without database, host, password or key overrides.')
    if (ROOT / '.artifacts/mariadb').exists():
        raise RuntimeError('Preserve the existing MariaDB installation. Follow the manual start steps.')
    if not ENV.exists() and not INSTANCE.exists():
        data = ROOT / 'data'
        if data.exists() and any(p.name != 'logs' for p in data.iterdir()):
            raise RuntimeError('Existing storage detected. Restore its matching configuration and database.')
        return None
    if not (ENV.is_file() and (INSTANCE / 'root.key').is_file() and (INSTANCE / 'db/mysql').is_dir()):
        raise RuntimeError('Unmanaged or incomplete installation. Preserve .env, local/instance and data.')
    settings = dotenv_values(ENV)
    expected = {'DB_HOST': HOST, 'DB_USER': 'icapture', 'DB_NAME': 'icapture_db', 'FLASK_HOST': HOST}
    if any(settings.get(k) != v for k, v in expected.items()) or not all(settings.get(k) for k in (
            'DB_PORT', 'DB_PASSWORD', 'SECRET_KEY', 'CAMERA_CREDENTIAL_KEY', 'ADMIN_USERNAME', 'ADMIN_PASSWORD')):
        raise RuntimeError('Check the private local dashboard settings in .env. No values were replaced.')
    port = int(settings['DB_PORT'])
    if not 1024 <= port <= 65535:
        raise RuntimeError('Invalid local database port.')
    return settings


def connect(folder, port, password):
    conn = pymysql.connect(host=HOST, port=port, user='root', password=password,
                           connect_timeout=2, autocommit=True, charset='utf8mb4',
                           client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS)
    with conn.cursor() as cur:
        cur.execute('SELECT @@datadir')
        if Path(cur.fetchone()[0]).resolve() != (folder / 'db').resolve():
            conn.close()
            raise RuntimeError('The database belongs to a different installation.')
    return conn


@contextmanager
def database(folder, port):
    """Only shut down the child we started and authenticated against its own data directory."""
    free_port(port)
    password = (folder / 'root.key').read_text(encoding='ascii')
    with (LOCAL / 'mariadb.log').open('ab') as log:
        proc = subprocess.Popen([
            str(DB_HOME / 'bin/mariadbd.exe'), '--no-defaults', '--console',
            f'--basedir={DB_HOME}', f'--datadir={folder / "db"}', f'--port={port}',
            f'--bind-address={HOST}', '--max-allowed-packet=64M',
        ], cwd=DB_HOME, stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        deadline = time.monotonic() + 90
        try:
            while proc.poll() is None:
                try:
                    with connect(folder, port, password):
                        break
                except pymysql.OperationalError as exc:
                    if exc.args[0] != 2003 or time.monotonic() >= deadline:
                        raise
                    time.sleep(.35)
            else:
                raise RuntimeError('MariaDB did not start. See local/mariadb.log.')
            yield
        finally:
            if proc.poll() is None:
                try:
                    with connect(folder, port, (folder / 'root.key').read_text(encoding='ascii')) as db:
                        with db.cursor() as cursor:
                            cursor.execute('SHUTDOWN')
                    proc.wait(timeout=60)
                except (pymysql.MySQLError, subprocess.TimeoutExpired):
                    if proc.poll() is None:
                        print('Check local/mariadb.log before restarting. The database may still be stopping.')


def create_instance():
    # Initialize away from user state. Only publish a complete schema and its matching secrets.
    print('Creating a private, empty dashboard database ...', flush=True)
    port = free_port(0)
    with TemporaryDirectory(dir=LOCAL) as staging:
        folder = Path(staging)
        initial = secrets.token_hex(20)
        result = subprocess.run([str(DB_HOME / 'bin/mariadb-install-db.exe'),
                                 f'--datadir={folder / "db"}', f'--port={port}', f'--password={initial}'],
                                cwd=DB_HOME, capture_output=True)
        if result.returncode:
            raise RuntimeError('Database initialization failed. Check free disk space and the installation path.')
        key = folder / 'root.key'
        key.write_text(initial, encoding='ascii')
        config = folder / 'initial.env'
        config.write_text(configuration(port), encoding='utf-8')
        app_password = dotenv_values(config)['DB_PASSWORD']
        with database(folder, port), connect(folder, port, initial) as db, db.cursor() as cur:
            # Discard the temporary setup password before the first application start.
            private = secrets.token_hex(32)
            cur.execute('SET PASSWORD = PASSWORD(%s)', (private,))
            key.write_text(private, encoding='ascii')
            cur.execute((ROOT / 'database/schema.sql').read_text(encoding='utf-8'))
            while cur.nextset():
                pass
            cur.execute("CREATE USER 'icapture'@'127.0.0.1' IDENTIFIED BY %s", (app_password,))
            cur.execute("GRANT ALL ON icapture_db.* TO 'icapture'@'127.0.0.1'")
        # On Windows rename refuses an existing destination.
        folder.rename(INSTANCE)
        (INSTANCE / 'initial.env').rename(ENV)


def run(args):
    settings = check_target()
    if not args.setup_only:
        free_port(args.port)
    install_tools(args.core_only)
    if settings is None:
        create_instance()
        settings = check_target()
    port = int(settings['DB_PORT'])
    with database(INSTANCE, port):
        with pymysql.connect(host=HOST, port=port, user='icapture', password=settings['DB_PASSWORD'],
                             database='icapture_db') as db, db.cursor() as cur:
            cur.execute('SHOW TABLES')
            tables = {row[0] for row in cur.fetchall()}
            required = {'storage_settings', 'cameras', 'violations', 'footage_tests', 'citation_photos',
                        'rider_review_photos', 'footage_test_alerts', 'audit_logs', 'system_logs', 'admin_users'}
            if not required <= tables:
                raise RuntimeError('Incomplete database schema. Check the matching installation before starting.')
        print('Database ready. Initial login is in .env (ADMIN_USERNAME and ADMIN_PASSWORD).', flush=True)
        if args.setup_only:
            return
        os.environ['FLASK_PORT'] = str(args.port)
        from app import serve
        print(f'Open http://{HOST}:{args.port}/ when ready. Press Ctrl+C here to stop.', flush=True)
        serve(open_browser=not args.no_browser)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setup-only', action='store_true')
    parser.add_argument('--core-only', action='store_true')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--port', type=int, default=5000)
    options = parser.parse_args()
    if sys.platform != 'win32':
        sys.exit('Use HOW_TO_RUN.md for a manual installation on this platform.')
    LOCAL.mkdir(exist_ok=True)
    try:
        with FileLock(LOCAL / 'launcher.lock', timeout=0):
            run(options)
    except Timeout:
        sys.exit('Another launcher owns this installation.')
    except KeyboardInterrupt:
        sys.exit('Setup interrupted.')
    except (OSError, RuntimeError, ValueError, pymysql.MySQLError, subprocess.CalledProcessError) as error:
        sys.exit(f'Setup stopped. {error}')
