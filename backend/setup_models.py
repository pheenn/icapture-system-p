"""Opt-in, checksum-pinned local detectors. See docs/HELMET_SETUP.md for licenses."""
import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent
HELMET = (
    'https://huggingface.co/Smolry/Helmet-classifer/resolve/'
    '91e498a0a6bf2972ec52c36fc5ed0724341bc461/helmet.onnx',
    'd7f1c2a38c341d55dae7478f3ba19a27ac2b3a6d4006cd843eebebbc5508888a',
)
BIKE = (
    'https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov5su.pt',
    '054272ddbbb3035cea7ff6b97e5becea63d2cc57a4f06a2a8133f4d1a56e74ed',
)


def fetch_checked(url, expected, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if hashlib.sha256(dest.read_bytes()).hexdigest() == expected:
            return
        raise FileExistsError(f'Refusing to overwrite different weights at {dest}')
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        downloaded = Path(tmp) / 'weights'
        with urlopen(url, timeout=120) as source, downloaded.open('wb') as output:
            shutil.copyfileobj(source, output)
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
    parser.add_argument('--motorcycle-only', action='store_true')
    parser.add_argument('--from-dir', type=Path, help='Use previously downloaded original files')
    args = parser.parse_args()

    def source(name, spec):
        return (args.from_dir.resolve() / name).as_uri() if args.from_dir else spec[0]

    fetch_checked(source('yolov5su.pt', BIKE), BIKE[1], ROOT / 'yolov5su.pt')
    if not args.motorcycle_only:
        target = ROOT / 'models' / 'helmet' / 'helmet.onnx'
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            original = Path(tmp) / 'original.onnx'
            converted = Path(tmp) / 'helmet.onnx'
            fetch_checked(source('helmet.onnx', HELMET), HELMET[1], original)
            single_frame_export(original, converted)
            fetch_checked(converted.as_uri(), hashlib.sha256(converted.read_bytes()).hexdigest(), target)
    print('Local models installed. Existing custom best.pt takes priority.')


if __name__ == '__main__':
    main()
