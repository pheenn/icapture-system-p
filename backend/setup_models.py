"""Opt-in, checksum-pinned local detectors. See docs/HELMET_SETUP.md for licenses."""
import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
PLATE = (
    'https://huggingface.co/gkes-lab/motorcycle-license-plate-detection/resolve/'
    'a1e5640d6cd1e64c2aa2835016dd7f8e6a2e0525/yolov8_best_plate_detector.pt',
    'efbf06004afba6e4be92416ba1c4d79c73da2c0cf2b4b8b87ccc885142b605f7',
)
HELMET = (
    'https://huggingface.co/Smolry/Helmet-classifer/resolve/'
    '91e498a0a6bf2972ec52c36fc5ed0724341bc461/helmet.onnx',
    'd7f1c2a38c341d55dae7478f3ba19a27ac2b3a6d4006cd843eebebbc5508888a',
)
BIKE = (
    'https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov5su.pt',
    '054272ddbbb3035cea7ff6b97e5becea63d2cc57a4f06a2a8133f4d1a56e74ed',
)


def download(url, output):
    # Some connections time out on the 170 MiB language bundle. Request
    # bounded sections when possible and verify the whole archive below.
    if not (url.startswith('https:') and '/tesseract-' in url):
        with urlopen(url, timeout=180) as source:
            shutil.copyfileobj(source, output)
        return
    chunk = 4 * 1024 * 1024
    while True:
        start = output.tell()
        req = Request(url, headers={'Range': f'bytes={start}-{start + chunk - 1}'})
        with urlopen(req, timeout=180) as source:
            if source.status == 200 and start == 0:
                shutil.copyfileobj(source, output)
                return
            span, total = source.headers.get('Content-Range', '').split('/')
            if not span.startswith(f'bytes {start}-'):
                raise ValueError('Unexpected Tesseract download range')
            shutil.copyfileobj(source, output)
            if output.tell() == int(total):
                return
            if output.tell() <= start:
                raise OSError('Empty Tesseract download')


def fetch_checked(url, expected, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if hashlib.sha256(dest.read_bytes()).hexdigest() == expected:
            return
        raise FileExistsError(f'Refusing to overwrite different weights at {dest}')
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        downloaded = Path(tmp) / 'weights'
        with downloaded.open('wb') as output:
            download(url, output)
        if hashlib.sha256(downloaded.read_bytes()).hexdigest() != expected:
            raise ValueError('Model checksum mismatch')
        downloaded.rename(dest)


def single_frame_export(source, dest):
    """Specialize only the pinned static batch-8 graph for one image."""
    import onnx
    from onnx import numpy_helper

    model = onnx.load(source)
    graph = model.graph
    for tensor in [graph.input[0], graph.output[0]]:
        dims = tensor.type.tensor_type.shape.dim
        if dims[0].dim_value != 8:
            raise ValueError('Unexpected model batch size')
        dims[0].dim_value = 1
    # Discard intermediate shape annotations referring to the old batch.
    del graph.value_info[:]
    shapes = {node.input[1] for node in graph.node if node.op_type == 'Reshape'}
    for tensor in graph.initializer:
        if tensor.name in shapes:
            shape = numpy_helper.to_array(tensor).copy()
            if shape[0] == 8:
                shape[0] = 1
                tensor.CopyFrom(numpy_helper.from_array(shape, tensor.name))
    for item in model.metadata_props:
        if item.key == 'batch':
            item.value = '1'
    onnx.checker.check_model(model)
    onnx.save(model, dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--motorcycle-only', action='store_true')
    group.add_argument('--plate-only', action='store_true', help='Install just plate YOLO and Tesseract')
    group.add_argument('--without-plate', action='store_true', help='Helmet and motorcycle models only')
    parser.add_argument('--from-dir', type=Path, help='Use previously downloaded original files')
    args = parser.parse_args()

    def source(name, spec):
        return (args.from_dir.resolve() / name).as_uri() if args.from_dir else spec[0]

    if not args.plate_only:
        fetch_checked(source('yolov5su.pt', BIKE), BIKE[1], ROOT / 'yolov5su.pt')
    if not args.motorcycle_only and not args.plate_only:
        target = ROOT / 'models' / 'helmet' / 'helmet.onnx'
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            original = Path(tmp) / 'original.onnx'
            converted = Path(tmp) / 'helmet.onnx'
            fetch_checked(source('helmet.onnx', HELMET), HELMET[1], original)
            single_frame_export(original, converted)
            fetch_checked(converted.as_uri(), hashlib.sha256(converted.read_bytes()).hexdigest(), target)
    if not args.motorcycle_only and not args.without_plate:
        from setup_plate import install
        install(source('yolov8_best_plate_detector.pt', PLATE), PLATE[1], fetch_checked, args.from_dir)
    print('Local model setup complete.')


if __name__ == '__main__':
    main()
