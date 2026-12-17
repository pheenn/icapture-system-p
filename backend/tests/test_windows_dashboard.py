"""The portable laptop setup can create a new instance, but never repurpose an existing one."""
from io import StringIO
from pathlib import Path
import shutil

from cryptography.fernet import Fernet
from dotenv import dotenv_values
import pytest

import windows_dashboard as launcher


@pytest.fixture
def clone(tmp_path, monkeypatch):
    shutil.copy(Path(__file__).resolve().parents[2] / '.env.example', tmp_path)
    for name, location in {
        'ROOT': tmp_path, 'LOCAL': tmp_path / 'local', 'INSTANCE': tmp_path / 'local/instance',
        'ENV': tmp_path / '.env',
    }.items():
        monkeypatch.setattr(launcher, name, location)
    for key in ('DB_HOST', 'DB_PORT', 'DB_PASSWORD', 'DB_NAME', 'DB_USER', 'FLASK_HOST',
                'ADMIN_USERNAME', 'ADMIN_PASSWORD', 'SECRET_KEY', 'CAMERA_CREDENTIAL_KEY'):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def test_generated_settings_are_local_and_unique(clone):
    first, second = [dotenv_values(stream=StringIO(launcher.configuration(3308))) for _ in range(2)]
    assert first['DB_HOST'] == first['FLASK_HOST'] == '127.0.0.1'
    assert first['DB_PORT'] == '3308'
    assert first['DB_USER'] == 'icapture'
    assert first['DB_NAME'] == 'icapture_db'
    assert first['HELMET_DETECTION_MODE'] == 'local'
    names = ('ADMIN_PASSWORD', 'SECRET_KEY', 'CAMERA_CREDENTIAL_KEY', 'DB_PASSWORD')
    assert all(first[name] and first[name] != second[name] for name in names)
    assert len({first[name] for name in names}) == len(names)
    Fernet(first['CAMERA_CREDENTIAL_KEY'])


@pytest.mark.parametrize('existing', ['.env', 'data/runtime/admin.json', 'data/evidence/rider.jpg',
                                      '.artifacts/mariadb/data/my.ini', 'local/instance/root.key'])
def test_installation_guard_preserves_unmanaged_state(clone, existing):
    path = clone / existing
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text('existing')
    with pytest.raises(RuntimeError):
        launcher.check_target()
    assert path.read_text() == 'existing'


def test_launcher_allows_logs_then_requires_matching_local_settings(clone, monkeypatch):
    (clone / 'data/logs').mkdir(parents=True)
    assert launcher.check_target() is None
    (launcher.INSTANCE / 'db/mysql').mkdir(parents=True)
    (launcher.INSTANCE / 'root.key').write_text('fixture')
    contents = launcher.configuration(3310)
    launcher.ENV.write_text(contents, encoding='utf-8')
    assert launcher.check_target()['DB_PORT'] == '3310'
    with monkeypatch.context() as patch:
        patch.setenv('DB_HOST', 'remote.example')
        with pytest.raises(RuntimeError, match='overrides'):
            launcher.check_target()
    assert launcher.ENV.read_text(encoding='utf-8') == contents
    launcher.ENV.write_text(contents.replace('DB_NAME=icapture_db', 'DB_NAME=other'), encoding='utf-8')
    with pytest.raises(RuntimeError, match='settings'):
        launcher.check_target()
