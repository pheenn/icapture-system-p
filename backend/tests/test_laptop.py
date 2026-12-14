"""Checks that the first-run launcher never installs into the system Python."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class LaptopTests(unittest.TestCase):
    def test_missing_video_stops_before_setup(self):
        script = Path(__file__).resolve().parents[2] / 'try_video.py'
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run([sys.executable, str(script), '--no-open', 'missing file.mp4'],
                                    cwd=temp, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Choose an existing video', result.stderr)

    def test_reuse_installed_cpu_wheels_offline(self):
        import try_video

        with tempfile.TemporaryDirectory() as temp:
            pins = Path(temp) / 'requirements.txt'
            pins.write_text('torch==2.0.1\n')
            with patch.object(try_video, 'REQUIREMENTS', pins), patch.object(
                    try_video.metadata, 'version', return_value='2.0.1+cpu'):
                self.assertTrue(try_video.packages_ready())
                pins.write_text('torch==2.1.0\n')
                self.assertFalse(try_video.packages_ready())

    def test_new_install_uses_the_project_environment(self):
        import try_video

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(try_video, 'ROOT', root):
                executable = try_video.environment_python()
                self.assertTrue(executable.is_file())
                self.assertTrue(executable.is_relative_to(root / '.venv'))
                self.assertEqual(try_video.environment_python(), executable)
