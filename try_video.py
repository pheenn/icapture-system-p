"""Choose a local clip, prepare iCapture if needed and open a private visual review."""
import argparse
from datetime import datetime
from importlib import metadata
import os
from pathlib import Path
import platform
import subprocess
import sys
import venv
import webbrowser

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / 'backend'
REQUIREMENTS = BACKEND / 'requirements.txt'


def packages_ready():
    """The project pins direct dependencies. Accept local wheel tags such as +cpu."""
    for line in REQUIREMENTS.read_text(encoding='utf-8').splitlines():
        pin = line.partition('#')[0].strip()
        if not pin:
            continue
        name, version = pin.split('==')
        try:
            if metadata.version(name).split('+')[0] != version:
                return False
        except metadata.PackageNotFoundError:
            return False
    return True


def environment_python():
    folder = ROOT / '.venv'
    python = folder / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        print('Creating a private Python environment in .venv ...', flush=True)
        venv.create(folder, with_pip=True)
    return python


def choose_video():
    try:
        from tkinter import Tk, filedialog
    except ImportError:
        raise SystemExit('No file picker available. Run try_video.py with a path to your clip.')
    window = Tk()
    window.withdraw()
    try:
        return filedialog.askopenfilename(
            parent=window, title='iCapture - Choose a local video',
            filetypes=[('Video', '*.mp4 *.avi *.mov *.mkv *.m4v'), ('All files', '*.*')])
    finally:
        window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', nargs='?', help='File to test. Omit to open a file picker.')
    parser.add_argument('--no-open', action='store_true', help='Save without launching a browser')
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 11) or sys.maxsize <= 2**32:
        parser.error('Use 64-bit Python 3.11 for the pinned model dependencies.')
    selected = args.video or choose_video()
    if not selected:
        return 0
    clip = Path(selected).expanduser().resolve()
    if not clip.is_file():
        parser.error('Choose an existing video on your computer.')

    python = [sys.executable, '-X', 'utf8']
    if not packages_ready():
        # Re-enter from the project environment before installing anything.
        if Path(sys.prefix).resolve() != (ROOT / '.venv').resolve():
            flags = ['--no-open'] if args.no_open else []
            return subprocess.call([str(environment_python()), '-X', 'utf8', str(ROOT / 'try_video.py'),
                                    str(clip), *flags], cwd=ROOT)
        print('Installing packages in .venv. The first setup needs internet access.', flush=True)
        pip = python + ['-m', 'pip', 'install']
        if sys.platform in ('win32', 'linux') and platform.machine().lower() in ('amd64', 'x86_64'):
            subprocess.run(pip + ['torch==2.0.1', 'torchvision==0.15.2',
                                  '--index-url', 'https://download.pytorch.org/whl/cpu'], check=True)
        subprocess.run(pip + ['-r', str(REQUIREMENTS)], check=True)

    helmet_installed = any(p.is_file() for p in (
        BACKEND / 'models/helmet/helmet.onnx', BACKEND / 'models/yolov5/best.pt'))
    if not helmet_installed or not (BACKEND / 'yolov5su.pt').is_file():
        print('Installing missing model files and checking their hashes ...', flush=True)
        flags = ['--motorcycle-only'] if helmet_installed else ['--without-plate']
        subprocess.run(python + [str(BACKEND / 'setup_models.py'), *flags], cwd=ROOT, check=True)

    output = ROOT / 'local' / 'reviews' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    print('Processing locally. Keep this window open until the review is ready.', flush=True)
    subprocess.run(python + [str(BACKEND / 'replay.py'), str(clip), '--fps', '4',
                             '--review-dir', str(output)], cwd=ROOT, check=True,
                   env=dict(os.environ, YOLO_OFFLINE='true', YOLO_AUTOINSTALL='false'))
    page = output / 'index.html'
    print(f'Your review is ready. Open {page}', flush=True)
    if not args.no_open:
        webbrowser.open(page.as_uri())
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f'iCapture stopped. Check the error above and HOW_TO_RUN.md.\n{exc}')
