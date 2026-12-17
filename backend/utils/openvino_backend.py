"""OpenVINO model preparation with safe fallback to the existing runtimes.

The pinned PyTorch/ONNX checkpoints remain the source of truth. This module
generates an OpenVINO IR only for the selected Intel device, caches compiled
kernels in-process via Ultralytics, and returns ``None`` whenever OpenVINO is
missing, the requested device is unavailable, or conversion fails. Callers
must therefore treat an OpenVINO model as an optional accelerator.
"""

import ast
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Mapping

from config import OPENVINO_CONFIG
from utils.logger import get_logger

logger = get_logger('openvino_backend')

_cache_install_lock = Lock()
_replay = ContextVar('replay_acceleration', default=False)


@contextmanager
def replay_acceleration():
    """Prefer prebuilt GPU models for replay without changing live detector settings."""
    token = _replay.set(True)
    try:
        yield
    finally:
        _replay.reset(token)


def _import_openvino():
    try:
        import openvino as ov
        return ov
    except Exception as error:  # ImportError or a broken native install
        logger.debug('OpenVINO import unavailable: %s', error)
        return None


def _install_compile_cache(ov):
    """Make every later ``ov.Core()`` instance use the compiled-kernel cache."""
    with _cache_install_lock:
        _configure_cache(ov)


def _configure_cache(ov):
    if _replay.get() or not OPENVINO_CONFIG.get('compile_cache', True):
        return
    cache_dir = Path(OPENVINO_CONFIG['cache_dir'])
    cache_dir.mkdir(parents=True, exist_ok=True)
    if getattr(ov, '_icapture_cache_installed', False):
        return
    original = ov.Core

    def core_with_cache(*args, **kwargs):
        core = original(*args, **kwargs)
        try:
            core.set_property({'CACHE_DIR': str(cache_dir)})
        except Exception as error:
            logger.warning('Could not enable OpenVINO compile cache: %s', error)
        return core

    ov.Core = core_with_cache
    ov._icapture_cache_installed = True
    ov._icapture_cache_dir = cache_dir
    logger.info('OpenVINO compiled-kernel cache: %s', cache_dir)


def _core(ov):
    _install_compile_cache(ov)
    return ov.Core()


def available_devices():
    ov = _import_openvino()
    if ov is None:
        return []
    try:
        return list(_core(ov).available_devices)
    except Exception as error:
        logger.debug('OpenVINO device probe failed: %s', error)
        return []


def active_device():
    """Return the Ultralytics/OpenVINO device string, or ``None`` to fall back."""
    enabled = OPENVINO_CONFIG.get('enabled', 'false')
    if _replay.get() and 'OPENVINO_ENABLED' not in os.environ:
        enabled = 'auto'
    if enabled not in ('true', '1', 'yes', 'on', 'auto'):
        return None
    ov = _import_openvino()
    if ov is None:
        return None
    requested = str(OPENVINO_CONFIG.get('device', 'GPU')).strip().upper()
    devices = [device.upper() for device in available_devices()]
    if requested == 'GPU' or requested.startswith('GPU.'):
        if requested == 'GPU' and requested not in devices:
            requested = next((d for d in devices if d.startswith('GPU.')), requested)
        if requested not in devices:
            logger.warning('OpenVINO device %s is unavailable, using fallback', requested)
            return None
        return 'intel:' + requested.lower()
    if requested == 'CPU':
        if not OPENVINO_CONFIG.get('allow_cpu', False):
            logger.info('OpenVINO CPU is opt-in; using the existing CPU runtime')
            return None
        if 'CPU' in (device.upper() for device in devices):
            return 'intel:cpu'
    logger.warning('Unsupported OpenVINO device %s; using fallback', requested)
    return None


def _sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _source_signature(source):
    return {'sha256': _sha256(source), 'size': source.stat().st_size}


def _onnx_metadata(path, image_size, dynamic):
    """Only convert named, batch-one-compatible Ultralytics detection graphs."""
    import onnx
    model = onnx.load(str(path), load_external_data=False)
    metadata = {item.key: item.value for item in model.metadata_props}
    names = _normalize_names(ast.literal_eval(metadata['names']))
    args = ast.literal_eval(metadata.get('args', '{}'))
    dims = [d.dim_value for d in model.graph.input[0].type.tensor_type.shape.dim]
    if (metadata.get('task') != 'detect' or not names or args.get('nms')
            or len(dims) != 4 or dims[1] != 3
            or (dynamic and (dims[0] != 0 or dims[2:] != [0, 0] or not args.get('dynamic')))
            or (not dynamic and dims != [1, 3, image_size, image_size])):
        raise ValueError('Unexpected ONNX task, input dimensions or postprocessing')
    return names, int(metadata['stride'])


def _normalize_names(names):
    if not names:
        return None
    if isinstance(names, Mapping):
        return {int(key): str(value) for key, value in names.items()}
    if isinstance(names, (list, tuple)):
        return {index: str(value) for index, value in enumerate(names)}
    return None


def _identity(source, image_size, precision):
    key = {
        'format': 2, 'source': _source_signature(source), 'image_size': image_size,
        'dynamic': source.suffix.lower() == '.pt', 'precision': precision,
        'ultralytics': version('ultralytics'), 'onnx': version('onnx'),
    }
    if key['dynamic']:
        key.update(torch=version('torch'), opset=12)
    if precision:
        key['openvino'] = version('openvino')
    return key


def _cache_path(root, label, identity):
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
    size = identity['image_size']
    precision = identity['precision']
    if precision:
        return root / f'{label}_{size}_{precision}_{digest}_openvino_model'
    return root / 'sources' / f'{label}_{size}_{digest}'


def _write_manifest(folder, identity, files):
    checksums = {name: _sha256(folder / name) for name in files}
    (folder / 'icapture.json').write_text(
        json.dumps({'identity': identity, 'files': checksums}, indent=2), encoding='utf-8')


def _valid_model(folder, identity, files):
    try:
        manifest = json.loads((folder / 'icapture.json').read_text(encoding='utf-8'))
        return (manifest['identity'] == identity
                and set(manifest['files']) == set(files)
                and {item.name for item in folder.glob('*.xml')} ==
                    {name for name in files if name.endswith('.xml')}
                and all((folder / name).stat().st_size > 0
                        and _sha256(folder / name) == manifest['files'][name]
                        for name in files))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _prepare_bundle(source, label, identity, files, build, *, allow_conversion=True):
    """Publish a new immutable directory only after all artifacts are ready."""
    root = Path(OPENVINO_CONFIG['model_dir'])
    target = _cache_path(root, label, identity)
    if _valid_model(target, identity, files):
        return target
    if not allow_conversion:
        return None
    from filelock import FileLock
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(target) + '.lock', timeout=30):
        if _valid_model(target, identity, files):
            return target
        if target.exists():
            raise ValueError(f'Invalid generated model in {target.name}, refusing to overwrite')
        with TemporaryDirectory(dir=target.parent) as temporary:
            staged = Path(temporary) / 'model'
            staged.mkdir()
            build(staged)
            if _source_signature(source) != identity['source']:
                raise RuntimeError('Source weights changed during export')
            _write_manifest(staged, identity, files)
            if not _valid_model(staged, identity, files):
                raise ValueError('Incomplete generated model')
            staged.rename(target)
    return target


def prepare_onnx(source, label, image_size):
    """Reproduce the PyTorch minimum-rectangle transform with dynamic ONNX."""
    source = Path(source)
    if source.suffix.lower() != '.pt' or not source.is_file():
        raise ValueError('Expected a local PyTorch checkpoint for ONNX export')
    identity = _identity(source, image_size, None)
    filename = f'{label}.onnx'

    def export(folder):
        from ultralytics import YOLO
        # Ultralytics writes next to the checkpoint. Isolate it from the
        # original weights and any previously exported sibling files.
        copied = folder.parent / f'{label}.pt'
        shutil.copyfile(source, copied)
        model = YOLO(str(copied))
        expected_names = dict(model.names)
        exported = Path(model.export(format='onnx', imgsz=image_size, dynamic=True,
                                     simplify=False, opset=identity['opset'], device='cpu'))
        names, _ = _onnx_metadata(exported, image_size, True)
        if names != expected_names:
            raise ValueError('ONNX export changed the class mapping')
        shutil.copyfile(exported, folder / filename)

    return _prepare_bundle(source, label, identity, [filename], export) / filename


def prepare_model(source, label, image_size=None, names=None, precision=None):
    """Prepare an optional IR with the source graph's labels or return None."""
    if active_device() is None:
        return None
    try:
        source = Path(source)
        if (source.suffix.lower() not in ('.pt', '.onnx') or not source.is_file()
                or source.stat().st_size < 1024):
            return None
        precision = (precision or OPENVINO_CONFIG['precision']).lower()
        if precision not in ('fp16', 'fp32'):
            raise ValueError('Expected fp16 or fp32 weight precision')
        size = int(image_size or 640)
        identity = _identity(source, size, precision)
        files = [f'{label}.xml', f'{label}.bin', 'metadata.yaml']

        def convert(folder):
            import openvino as ov
            import yaml
            dynamic = identity['dynamic']
            graph = prepare_onnx(source, label, size) if dynamic else source
            model_names, stride = _onnx_metadata(graph, size, dynamic)
            model = _core(ov).read_model(str(graph))
            for key, value in {
                'model_type': 'YOLO', 'reverse_input_channels': True,
                'pad_value': 114, 'scale_values': [255.0],
                'resize_type': 'fit_to_window_letterbox',
            }.items():
                model.set_rt_info(value, ['model_info', key])
            ov.save_model(model, str(folder / files[0]), compress_to_fp16=(precision == 'fp16'))
            metadata = {
                'version': identity['ultralytics'], 'stride': stride, 'task': 'detect',
                'batch': 1, 'imgsz': [size, size], 'names': model_names,
                'args': {'dynamic': dynamic, 'nms': False},
            }
            (folder / 'metadata.yaml').write_text(
                yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True), encoding='utf-8')

        return _prepare_bundle(source, label, identity, files, convert,
                               allow_conversion=not _replay.get() and OPENVINO_CONFIG.get('auto_convert', True))
    except Exception as error:
        logger.warning('OpenVINO %s preparation failed, using fallback: %s', label, error)
        return None


def model_device_suffix(device):
    """Map an Ultralytics device string to a short health/metrics value."""
    if not device:
        return None
    device = str(device).lower()
    if device.startswith('intel:gpu'):
        return 'gpu'
    if device.startswith('intel:cpu'):
        return 'cpu'
    return None
