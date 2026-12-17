"""Install optional LTO demonstration data only in a fresh, configured schema."""
import sys

import pymysql

from apply_migration import migrate_simulation
from config import BASE_DIR, DATABASE_CONFIG


def install():
    options = {k: v for k, v in DATABASE_CONFIG.items() if k not in ('pool_size', 'max_overflow')}
    sql = (BASE_DIR / 'database/lto_simulation.sql').read_text(encoding='utf-8')
    with pymysql.connect(**options, client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS) as db:
        with db.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK('icapture_install_simulation', 0)")
            if cursor.fetchone()[0] != 1:
                raise RuntimeError('Another installer is running.')
            cursor.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=database()")
            names = {row[0].lower() for row in cursor.fetchall()}
            if 'violations' not in names:
                raise RuntimeError('Initialize the base schema before installing the optional demo.')
            if any(name.startswith('lto_') or name == 'violation_notifications' for name in names):
                raise RuntimeError('Simulation objects already exist. No tables or records were replaced.')
            cursor.execute(sql)
            while cursor.nextset():
                pass
            migrate_simulation(cursor)
            db.commit()


if __name__ == '__main__':
    if not (BASE_DIR / '.env').is_file():
        sys.exit('Configure the target database in the project .env before running the installer.')
    try:
        install()
    except (RuntimeError, pymysql.MySQLError) as exc:
        sys.exit(f'LTO installation stopped. {exc}')
    print('Optional simulation installed.')
