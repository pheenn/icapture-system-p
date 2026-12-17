"""Install an isolated Windows OCR runtime and check both components before use."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import tempfile

from config import BASE_DIR, OCR_CONFIG, PLATE_MODEL, _find_tesseract_path


MAMBA = (
    'https://conda.anaconda.org/conda-forge/win-64/micromamba-2.10.0-0.tar.bz2',
    '6283f25f8142606d86e81a43c7103b5d4f1d5c2027e3f9d7326eff23b33930d8',
)


def prepare_ocr(fetch, offline):
    from modules.plate_recognition import probe_tesseract
    if probe_tesseract(OCR_CONFIG['tesseract_cmd']):
        return
    prefix = BASE_DIR / 'local' / 'ocr'
    if (os.environ.get('TESSERACT_CMD') or sys.platform != 'win32'
            or platform.machine().lower() not in ('amd64', 'x86_64')):
        raise RuntimeError('Install Tesseract with eng.traineddata and check TESSERACT_CMD and TESSDATA_PREFIX.')
    if prefix.exists() and any(prefix.iterdir()):
        raise RuntimeError(f'Cannot use the existing OCR environment at {prefix}. Repair it or set TESSERACT_CMD.')
    print('Installing Tesseract and English language data in local/ocr ...', flush=True)
    cache = BASE_DIR / '.cache' / 'ocr-setup'
    def package(url, digest):
        dest = cache / url.rsplit('/', 1)[1]
        source = (offline.resolve() / dest.name).as_uri() if offline else url
        fetch(source, digest, dest)
        return dest

    archive = package(*MAMBA)
    manifest = Path(__file__).with_name('ocr-win64.lock').read_text().splitlines()
    packages = []
    for line in manifest:
        if line.startswith('https://'):
            url, digest = line.split('#')
            packages.append(f'{package(url, digest).as_uri()}#{digest}')
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        tool = Path(folder) / 'micromamba.exe'
        spec = Path(folder) / 'packages.txt'
        spec.write_text('@EXPLICIT\n' + '\n'.join(packages), encoding='utf-8')
        with tarfile.open(archive) as bundle:
            tool.write_bytes(bundle.extractfile('Library/bin/micromamba.exe').read())
        # Build outside the configured prefix. Failed downloads must not replace
        # an existing install or leave an apparently usable executable.
        with tempfile.TemporaryDirectory(dir=BASE_DIR) as staging:
            target = Path(staging) / 'ocr'
            subprocess.run([str(tool), 'create', '--no-rc', '--yes', '--prefix', str(target),
                            '--offline', '--file', str(spec)],
                           env=dict(os.environ, MAMBA_ROOT_PREFIX=str(cache / 'mamba')), check=True)
            prefix.parent.mkdir(parents=True, exist_ok=True)
            if prefix.is_dir():
                prefix.rmdir()  # Only an empty destination may be replaced.
            target.rename(prefix)
    OCR_CONFIG['tesseract_cmd'] = _find_tesseract_path()
    if not probe_tesseract(OCR_CONFIG['tesseract_cmd']):
        raise RuntimeError('Installed Tesseract failed its English OCR check.')


def check(model, image=None, expected=None):
    import cv2
    import numpy as np
    from modules.plate_recognition import PlateRecognizer

    if not model.is_file():
        raise FileNotFoundError(f'Missing plate model at {model}')
    reader = PlateRecognizer(model_path=model)
    if reader.plate_model is None:
        raise RuntimeError(f'Cannot load the plate detector: {reader.plate_model_error}')
    if not reader.ocr_ready:
        raise RuntimeError('Tesseract could not read the English test line.')
    frame = cv2.imread(str(image)) if image else np.zeros((320, 480, 3), dtype=np.uint8)
    if frame is None:
        raise ValueError('Cannot open the supplied image.')
    reader.plate_model.predict(frame, verbose=False)
    print('Plate YOLO inference and Tesseract English OCR passed.')
    if image:
        result = reader.recognize_plate(frame, save_image_file=False)
        if result.get('detection_source') != 'yolo' or result.get('regions_found') != 1:
            raise ValueError('Expected one YOLO plate detection in the sample.')
        if not result.get('is_valid') or result['plate_number'] != expected:
            raise ValueError('OCR did not produce the expected plate suggestion.')
        print('One YOLO crop and exact plate text verified. No live record was created.')


def install(url, digest, fetch, offline):
    prepare_ocr(fetch, offline)
    if PLATE_MODEL.exists():
        if hashlib.sha256(PLATE_MODEL.read_bytes()).hexdigest() != digest:
            raise FileExistsError(f'Preserving a different plate model at {PLATE_MODEL}. '
                                  'Check your trusted model with python backend/setup_plate.py')
        check(PLATE_MODEL)
        return
    if os.getenv('PLATE_MODEL_PATH'):
        raise FileNotFoundError('Configured custom PLATE_MODEL_PATH is missing. Check the path first.')
    PLATE_MODEL.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PLATE_MODEL.parent) as temp:
        staged = Path(temp) / 'detector.pt'
        fetch(url, digest, staged)
        check(staged)
        staged.rename(PLATE_MODEL)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Check the local detector and OCR without a live alert.')
    parser.add_argument('--model', type=Path, default=PLATE_MODEL)
    parser.add_argument('--image', type=Path)
    parser.add_argument('--expected', type=lambda s: s.upper().replace('-', '').replace(' ', ''))
    args = parser.parse_args()
    if bool(args.image) != bool(args.expected):
        parser.error('Supply --image and --expected together.')
    check(args.model, args.image, args.expected)
