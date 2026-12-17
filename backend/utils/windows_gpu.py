"""Optional read-only Windows PDH counters. One query per process, no shell."""
import atexit
from collections import Counter
import ctypes as ct
import os
import re


class Value(ct.Structure):
    _fields_ = [('status', ct.c_uint32), ('number', ct.c_double)]


class Item(ct.Structure):
    _fields_ = [('name', ct.c_wchar_p), ('value', Value)]


class GPUCounters:
    def __init__(self):
        self.api = ct.WinDLL('pdh')
        self.query = ct.c_void_p()
        if self.api.PdhOpenQueryW(None, 0, ct.byref(self.query)):
            raise OSError('GPU counters unavailable')
        atexit.register(self.api.PdhCloseQuery, self.query)
        self.counters = {}
        for key, path in (
                ('engine', r'\GPU Engine(*)\Utilization Percentage'),
                ('dedicated', r'\GPU Adapter Memory(*)\Dedicated Usage'),
                ('shared', r'\GPU Adapter Memory(*)\Shared Usage')):
            handle = ct.c_void_p()
            if not self.api.PdhAddEnglishCounterW(self.query, path, 0, ct.byref(handle)):
                self.counters[key] = handle
        self.started = False

    def _values(self, key):
        if key not in self.counters:
            return {}
        size, count = ct.c_uint32(), ct.c_uint32()
        args = self.counters[key], 0x200, ct.byref(size), ct.byref(count)  # PDH_FMT_DOUBLE
        self.api.PdhGetFormattedCounterArrayW(*args, None)
        if not 0 < size.value < 16 * 1024**2:
            return {}
        buf = ct.create_string_buffer(size.value)
        if self.api.PdhGetFormattedCounterArrayW(*args, buf):
            return {}
        entries = ct.cast(buf, ct.POINTER(Item))
        return {entry.name: entry.value.number for entry in entries[:count.value]
                if entry.value.status in (0, 1) and entry.name}

    def read(self):
        if not self.counters or self.api.PdhCollectQueryData(self.query):
            return None
        engines, process = Counter(), Counter()
        for name, value in self._values('engine').items():
            match = re.match(r'pid_(\d+)_(.*)', name)
            if match:
                engines[match[2]] += value
                if int(match[1]) == os.getpid():
                    process[match[2]] += value
        def peak(values):
            return round(min(100, max(values.values())), 1) if self.started and values else None

        result = {'source': 'Windows PDH', 'utilization_percent': peak(engines),
                  'process_busiest_engine_percent': peak(process)}
        for key in ('dedicated', 'shared'):
            values = self._values(key)
            result[key + '_used_mb'] = round(sum(values.values()) / 2**20, 1) if values else None
        self.started = True
        return result
