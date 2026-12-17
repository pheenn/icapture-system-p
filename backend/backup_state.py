"""Windows backup helper. Run Backup-iCapture.ps1 to protect the destination and keys."""
import hashlib
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

from dotenv import dotenv_values
import pymysql


ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def database_state(options):
    tables = {}
    with pymysql.connect(**options) as db, db.cursor() as cursor:
        cursor.execute('START TRANSACTION READ ONLY')
        cursor.execute('SELECT COUNT(*) FROM footage_tests WHERE active_slot IS NOT NULL')
        if cursor.fetchone()[0]:
            raise RuntimeError('Wait for the active footage run to finish.')
        cursor.execute("SELECT setting_value FROM storage_settings WHERE setting_key='archive_storage_path'")
        archive = (cursor.fetchone() or [''])[0] or ''
        cursor.execute("SELECT table_name,engine FROM information_schema.tables "
                       "WHERE table_schema=database() AND table_type='BASE TABLE'")
        for table, engine in cursor.fetchall():
            if not re.fullmatch(r'[a-zA-Z0-9_]+', table) or engine != 'InnoDB':
                raise ValueError('Use a database-aware offline backup for nontransactional tables.')
            with db.cursor(pymysql.cursors.SSCursor) as rows:
                rows.execute(f"SELECT * FROM `{table}`")
                parts = sorted(hashlib.sha256(repr(row).encode()).digest() for row in rows)
            tables[table] = [len(parts), hashlib.sha256(b''.join(parts)).hexdigest()]
        db.rollback()
    return tables, archive.strip()


def inventory(archive, destination):
    folders, files = set(), {}
    roots = {name: ROOT / name for name in (
        'data/evidence', 'data/archive', 'data/violations', 'data/footage-tests',
        'data/pending-reviews', 'data/runtime', 'local/reviews')}
    if archive:
        custom = Path(archive)
        if not custom.is_absolute() or not custom.is_dir():
            raise RuntimeError('Connect the configured archive before backing up.')
        if custom.resolve() != roots['data/archive'].resolve():
            roots['custom-archive'] = custom
    for name, root in roots.items():
        if destination.is_relative_to(root.resolve()):
            raise ValueError('Backup destination overlaps the media directory.')
        if not root.exists():
            continue
        folders.add(name)
        for item in root.rglob('*'):
            if not item.resolve().is_relative_to(root.resolve()):
                raise ValueError('Check linked directories before copying media.')
            key = name + '/' + item.relative_to(root).as_posix()
            if item.is_dir():
                folders.add(key)
            elif item.is_file() and item.name not in {'server.lock', '.worker.lock'}:
                files[key] = (item, digest(item))
    default = ROOT / 'local/camera-test/road.mp4'
    if default.is_file():
        folders.add('local/camera-test')
        files['local/camera-test/road.mp4'] = (default, digest(default))
    return sorted(folders), files


def capture_build(destination):
    # Include the working source, even when a module has not yet been staged.
    with ZipFile(destination / 'source.zip', 'x', compression=ZIP_DEFLATED) as bundle:
        sources = [file for sub in ('backend', 'database', 'frontend') for file in (ROOT / sub).rglob('*')]
        for file in [*sources, *ROOT.iterdir()]:
            if (file.is_file() and file.suffix.lower() in {
                    '.py', '.cjs', '.js', '.css', '.sql', '.html', '.svg', '.webp', '.png', '.ico',
                    '.bat', '.ps1', '.md', '.ini', '.lock', '.txt', '.example'}
                    and 'models' not in file.relative_to(ROOT).parts
                    and (file.suffix != '.txt' or file.name.startswith(('requirements', 'constraints')))):
                bundle.write(file, file.relative_to(ROOT))
    inputs = [*ROOT.glob('backend/*.pt'), ROOT / 'local/camera-test/mediamtx.exe',
              ROOT / 'local/camera-test/LICENSE']
    inputs.extend(p for p in ROOT.glob('backend/models/**/*')
                  if p.suffix in {'.pt', '.onnx', '.xml', '.bin', '.json', '.yaml'})
    inputs.extend((ROOT / 'local/ocr').rglob('*'))
    python = Path(sys.base_prefix).resolve()
    if any(python.is_relative_to((ROOT / parent).resolve()) for parent in ('.artifacts/python', 'local/python')):
        inputs.extend(python.rglob('*'))
    assets = {}
    with ZipFile(destination / 'runtime.zip', 'x', compression=ZIP_DEFLATED, compresslevel=1) as bundle:
        for path in inputs:
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            if not path.resolve().is_relative_to(ROOT):
                raise ValueError('Check linked runtime assets before backup.')
            name = path.relative_to(ROOT).as_posix()
            bundle.write(path, name)
            if path.suffix in {'.pt', '.onnx', '.exe', '.xml', '.bin', '.json', '.yaml'}:
                assets[name] = digest(path)
    return dict(python=sys.version, packages={d.metadata['Name']: d.version for d in distributions()},
                assets=assets)


def backup(destination, dump):
    if not (destination / 'env.dpapi').is_file() or destination.is_relative_to(ROOT):
        raise ValueError('Use Backup-iCapture.ps1 with a new private destination outside the project.')
    env = dotenv_values(ROOT / '.env')
    for key in ('DB_HOST', 'DB_PORT', 'DB_USER', 'DB_PASSWORD', 'DB_NAME'):
        if key in os.environ and os.environ[key] != env.get(key):
            raise ValueError('The process and .env database settings differ. Verify the intended target.')
    options = dict(host=env.get('DB_HOST', 'localhost'), port=int(env.get('DB_PORT', 3306)),
                   user=env.get('DB_USER', 'root'), password=env.get('DB_PASSWORD') or '',
                   database=env.get('DB_NAME', 'icapture_db'), charset='utf8mb4')
    if options['host'] not in ('localhost', '127.0.0.1') or not re.fullmatch(r'[\w][\w-]*', options['database']):
        raise ValueError('This tool supports local MySQL or MariaDB installations only.')
    before, archive = database_state(options)
    folders, files = inventory(archive, destination)
    with (destination / 'database.sql').open('xb') as output:
        args = [dump, '--no-defaults', '--protocol=TCP', '-h', options['host'], '-P', str(options['port']),
                '--user=' + options['user'], '--single-transaction', '--skip-lock-tables',
                '--skip-add-drop-table', '--hex-blob', '--quick', '--default-character-set=utf8mb4',
                options['database']]
        subprocess.run(args, stdout=output, check=True, env=dict(os.environ, MYSQL_PWD=options['password']))
    for name in folders:
        (destination / name).mkdir(exist_ok=True, parents=True)
    hashes = {}
    for name, (source, expected) in files.items():
        target = destination / name
        shutil.copy2(source, target)
        if digest(target) != expected:
            raise OSError('File changed during backup. Retry when idle.')
        hashes[name] = expected
    build = capture_build(destination)
    if database_state(options) != (before, archive) or inventory(archive, destination) != (folders, files):
        raise RuntimeError('Database or media changed. Retry when the dashboard is stopped.')
    for name in ('env.dpapi', 'database.sql', 'source.zip', 'runtime.zip', 'my.ini.dpapi'):
        if name == 'my.ini.dpapi' and not (destination / name).exists():
            continue
        hashes[name] = digest(destination / name)
    with (destination / 'manifest.partial').open('x', encoding='utf-8') as out:
        json.dump(dict(tables=before, files=hashes, directories=folders, archive=archive, build=build),
                  out, indent=2)
    print(f'Checked {len(before)} tables and {len(files)} files.')


if __name__ == '__main__':
    backup(Path(sys.argv[1]).resolve(), sys.argv[2])
