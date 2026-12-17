"""Align two recordings by a shared event on their original media clocks."""
import math

import av
import numpy as np

from modules.footage_player import InvalidVideo, open_video


def alignment(helmet_time, plate_time, helmet_duration, plate_duration):
    """Keep all common footage, including the part before the shared event."""
    for role, marker, duration in (('helmet', helmet_time, helmet_duration),
                                   ('plate', plate_time, plate_duration)):
        if (type(marker) not in (int, float) or not 0 <= marker < 1e8
                or (duration is not None and marker >= duration)):
            raise InvalidVideo(f'Choose a sync time inside the {role} video.')
    offset = helmet_time - plate_time
    main, rear = max(0, offset), max(0, -offset)
    duration = min((d - start for d, start in ((helmet_duration, main), (plate_duration, rear))
                    if d is not None), default=None)
    return dict(helmet_time=helmet_time, plate_time=plate_time, helmet_start=main,
                plate_start=rear, duration=duration)


_RATE = 8000
_STEP = 80  # 10 ms between successive sound measurements
_SECONDS = 180
_NO_MATCH = 'No clear shared sound found. Mark the same event in each video.'


def _sound(path):
    # Keep the original audio/video start difference, including delayed audio.
    # Never persist or return audio samples to the browser.
    samples = np.zeros(_SECONDS * _RATE, dtype=np.float32)
    end = 0
    try:
        with open_video(path) as (container, video):
            if not container.streams.audio:
                raise InvalidVideo('Both videos need audio for sound matching. Enter the sync times instead.')
            audio = container.streams.audio[0]
            origin = float((video.start_time or 0) * video.time_base)
            convert = av.AudioResampler(format='fltp', layout='mono', rate=_RATE)
            for block in container.decode(audio):
                if block.pts is None:
                    continue
                if block.time - origin >= _SECONDS:
                    break
                for mono in convert.resample(block):
                    start = round((mono.time - origin) * _RATE)
                    lo, hi = max(0, start), min(len(samples), start + mono.samples)
                    if hi > lo:
                        samples[lo:hi] = mono.to_ndarray()[0, lo-start:hi-start]
                        end = max(end, hi)
    except (av.FFmpegError, ValueError, TypeError) as exc:
        if isinstance(exc, InvalidVideo):
            raise
        raise InvalidVideo(_NO_MATCH) from exc
    if end < _RATE * 2:
        raise InvalidVideo(_NO_MATCH)
    return samples[:end]


def _onsets(samples):
    # Correlate changes in energy in several bands. This is less sensitive to
    # different microphones, wind and automatic volume changes than raw audio.
    blocks = np.lib.stride_tricks.sliding_window_view(samples, _STEP * 2)[::_STEP]
    spectrum = np.abs(np.fft.rfft(blocks * np.hanning(_STEP * 2), axis=1))
    bands = np.stack([spectrum[:, a:b].mean(axis=1)
                      for a, b in ((3, 8), (8, 16), (16, 32), (32, 72))])
    changes = np.maximum(0, np.diff(np.log(bands + .001), axis=1))
    strength = changes.std(axis=1, keepdims=True)
    if strength.max() < .01:
        raise InvalidVideo(_NO_MATCH)
    return np.clip((changes - changes.mean(axis=1, keepdims=True)) /
                   np.maximum(strength, .01), -3, 8)


def match_sound(helmet, plate):
    """Suggest two editable marks only for a distinctive, non-repeating peak."""
    a, b = _onsets(_sound(helmet)), _onsets(_sound(plate))
    size = a.shape[1] + b.shape[1] - 1
    n = 1 << (size - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(a, n) * np.fft.rfft(b[:, ::-1], n), n)[:, :size]
    scores = corr.sum(axis=0) / math.sqrt((a*a).sum() * (b*b).sum())
    peak = int(scores.argmax())
    lag = peak - b.shape[1] + 1
    start_a, start_b = max(lag, 0), max(-lag, 0)
    common = min(a.shape[1] - start_a, b.shape[1] - start_b)
    score = scores[peak]
    scores[max(0, peak-15):peak+16] = 0
    if (common < 150 or not math.isfinite(score) or score < .13
            or score < 1.45 * scores.max() or score < 6 * scores.std()):
        raise InvalidVideo(_NO_MATCH)
    strength = (a[:, start_a:start_a+common] * b[:, start_b:start_b+common]).sum(axis=0)
    cue = int(strength.argmax()) + 2
    return dict(helmet_time=(start_a + cue) / 100, plate_time=(start_b + cue) / 100)
