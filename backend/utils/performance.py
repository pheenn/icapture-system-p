"""Bounded timing samples and cached host counters shared by health and profiling."""
from collections import Counter, OrderedDict, defaultdict, deque
import math
import shutil
import statistics
import subprocess
import sys
import threading
import time

import psutil


_cache = {'at': 0.0, 'value': {}}
CACHE_SECONDS = 3.0
_lock = threading.Lock()
_system_lock = threading.Lock()
_process = psutil.Process()
_samples = OrderedDict()
_counts = OrderedDict()
_windows_gpu = None
_last_cpu = None


def _bucket(store, camera_id, factory):
    key = str(camera_id) if camera_id is not None else None
    if key not in store:
        if len(store) >= 65:
            store.popitem(last=False)
        store[key] = factory()
    store.move_to_end(key)
    return store[key]


def observe(name, elapsed_ms, camera_id=None):
    if not math.isfinite(elapsed_ms) or elapsed_ms < 0:
        return
    with _lock:
        for scope in ((None, camera_id) if camera_id is not None else (None,)):
            timings = _bucket(_samples, scope, lambda: defaultdict(lambda: deque(maxlen=256)))
            timings[name].append(elapsed_ms)


def increment(name, camera_id=None, count=1):
    with _lock:
        for scope in ((None, camera_id) if camera_id is not None else (None,)):
            _bucket(_counts, scope, Counter)[name] += count


def stage_metrics(camera_id=None):
    key = str(camera_id) if camera_id is not None else None
    with _lock:
        values = {k: list(v) for k, v in _samples.get(key, {}).items()}
        counts = dict(_counts.get(key, {}))
    return {'counters': counts, 'timings_ms': {
        k: {'n': len(v), 'last': round(v[-1], 2),
            'median': round(statistics.median(v), 2),
            'p95': round(sorted(v)[math.ceil(.95 * len(v)) - 1], 2)}
        for k, v in values.items()}}


def _gpu():
    global _windows_gpu
    if sys.platform == 'win32' and _windows_gpu is not False:
        try:
            if _windows_gpu is None:
                from utils.windows_gpu import GPUCounters
                _windows_gpu = GPUCounters()
            result = _windows_gpu.read()
            if result:
                return result
        except (AttributeError, OSError, ValueError):
            _windows_gpu = False
    executable = shutil.which('nvidia-smi')
    if not executable:
        return None
    try:
        output = subprocess.run(
            [executable, '--query-gpu=name,utilization.gpu,memory.used,memory.total',
             '--format=csv,noheader,nounits'],
            capture_output=True, text=True, timeout=2, check=False,
        )
        line = (output.stdout or '').strip().splitlines()[0]
        name, utilization, used, total = [part.strip() for part in line.split(',')]
        return {
            'name': name,
            'utilization_percent': float(utilization),
            'memory_used_mb': float(used),
            'memory_total_mb': float(total),
        }
    except (IndexError, OSError, ValueError, subprocess.SubprocessError):
        return None


def system_metrics(force=False):
    """CPU, RAM and (when present) GPU utilization, sampled at most every 3 s."""
    with _system_lock:
        return _sample_system(force)


def _sample_system(force):
    global _last_cpu
    now = time.monotonic()
    if not force and _cache['value'] and 0 <= now - _cache['at'] < CACHE_SECONDS:
        return dict(_cache['value'])
    memory = psutil.virtual_memory()
    process_cpu = _process.cpu_percent(interval=None)
    # Flask requests can land on different threads. psutil.cpu_percent(None)
    # tracks a baseline per thread, so explicitly retain one host-wide interval.
    cpu = psutil.cpu_times()
    host_cpu = None
    if _last_cpu is not None:
        busy = cpu.user + cpu.system - _last_cpu.user - _last_cpu.system
        idle = cpu.idle - _last_cpu.idle
        if busy >= 0 and idle >= 0 and busy + idle:
            host_cpu = round(100 * busy / (busy + idle), 1)
    _last_cpu = cpu
    value = {
        'cpu_percent': host_cpu,
        'process_cpu_percent': (round(process_cpu / (psutil.cpu_count() or 1), 1)
                                if _cache['value'] else None),
        'ram_percent': round(memory.percent, 1),
        'ram_used_mb': round((memory.total - memory.available) / 1024 ** 2),
        'process_rss_mb': round(_process.memory_info().rss / 1024 ** 2),
        'gpu': _gpu(),
    }
    _cache['at'] = now
    _cache['value'] = value
    return dict(value)
