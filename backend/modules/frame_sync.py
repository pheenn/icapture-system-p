"""Timestamped frames, bounded camera queue, and legacy two-stream synchronization."""

import time
import threading
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass, field
from typing import Optional, Dict, List
import numpy as np
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).parent.parent))

from utils.logger import get_logger

logger = get_logger('frame_sync')

# Synchronization tolerance (frames within 100ms are considered synchronized)
SYNC_TOLERANCE_MS = 100
BUFFER_MAX_AGE_SECONDS = 2.0  # Drop frames older than 2 seconds

@dataclass
class TimestampedFrame:
    """Frame with timestamp and metadata"""
    frame: np.ndarray
    timestamp: float
    camera_type: str
    brightness: float = 0.0
    captured_at: float = field(default_factory=time.monotonic)
    sequence: Optional[int] = None
    
    def age(self) -> float:
        """Get frame age in seconds"""
        return time.monotonic() - self.captured_at

class PhotoBuffer:
    """Short per-stream history of immutable decoded frames, separate from the AI queue."""

    def __init__(self, max_bytes=80 * 1024 * 1024):
        self.max_bytes = max_bytes
        self.frames = deque()
        self.lock = threading.Lock()

    def add(self, frame, timestamp, captured_at, sequence):
        sample = TimestampedFrame(frame, timestamp, 'wide_angle', captured_at=captured_at, sequence=sequence)
        with self.lock:
            if self.frames and (self.frames[-1].frame.shape != frame.shape
                                or self.frames[-1].captured_at > captured_at):
                self.frames.clear()
            elif self.frames and self.frames[-1].captured_at == captured_at:
                # Windows can batch multiple decodes into one tick. Keep the
                # newest sample for that instant without erasing earlier views.
                self.frames.pop()
            self.frames.append(sample)
            limit = min(20, self.max_bytes // frame.nbytes)
            while self.frames and (len(self.frames) > limit or captured_at - self.frames[0].captured_at > .6):
                self.frames.popleft()

    def snapshot(self, *, sampled_at=None):
        with self.lock:
            if sampled_at is not None:
                # Regular detections already contribute their own measured views.
                self.frames = deque(frame for frame in self.frames if frame.captured_at != sampled_at)
            return tuple(self.frames)

    def clear(self):
        with self.lock:
            self.frames.clear()


@dataclass
class FramePair:
    """One main frame and an optional corresponding plate frame."""
    wide_frame: np.ndarray
    plate_frame: Optional[np.ndarray]
    timestamp: float
    # Recent plate-camera frames let OCR compensate for cameras mounted a few
    # metres apart.  The clearest plate may appear seconds before the rider
    # reaches the main camera.
    plate_frames: List[np.ndarray] = field(default_factory=list)
    camera_info: Dict[str, object] = field(default_factory=dict)
    wide_brightness: float = 0.0
    plate_brightness: float = 0.0
    is_synchronized: bool = True  # False if only one camera has frame
    photo_buffer: Optional[PhotoBuffer] = field(default=None, repr=False, compare=False)
    
    @property
    def has_both_cameras(self) -> bool:
        """Check if both cameras contributed frames"""
        return self.plate_frame is not None
    
    @property
    def age(self) -> float:
        """Get pair age in seconds"""
        return time.time() - self.timestamp


class FrameSynchronizer:
    """
    Buffers frames and produces synchronized pairs
    
    PRODUCTION READY: Handles missing frames, camera failures, and FPS differences
    """
    
    def __init__(self, sync_tolerance_ms=SYNC_TOLERANCE_MS, buffer_size=30):
        """
        Initialize frame synchronizer
        
        Args:
            sync_tolerance_ms: Maximum time difference for synchronization (milliseconds)
            buffer_size: Maximum frames to buffer per camera
        """
        self.sync_tolerance = sync_tolerance_ms / 1000.0  # Convert to seconds
        self.buffer_size = buffer_size
        
        # Rolling buffers for each camera (newest first)
        self.wide_buffer = deque(maxlen=buffer_size)
        self.plate_buffer = deque(maxlen=buffer_size)
        self.photo_buffer = PhotoBuffer()
        
        # Thread safety
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)
        
        # Statistics
        self.stats = {
            'pairs_created': 0,
            'wide_only': 0,  # Pairs with only wide-angle frame
            'sync_failures': 0,  # Failed to find matching frames
            'dropped_old_frames': 0
        }
        
        logger.info(f"FrameSynchronizer initialized (tolerance: {sync_tolerance_ms}ms, buffer: {buffer_size})")
    
    def add_frame(self, frame: np.ndarray, camera_type: str, brightness: float = 0.0,
                  *, timestamp=None, captured_at=None, sequence=None):
        """
        Add frame to buffer
        
        Args:
            frame: BGR image
            camera_type: 'wide_angle' or 'plate'
            brightness: Optional brightness value
        """
        if frame is None:
            return
        
        timestamped = TimestampedFrame(
            frame=frame,
            timestamp=time.time() if timestamp is None else timestamp,
            captured_at=time.monotonic() if captured_at is None else captured_at,
            sequence=sequence,
            camera_type=camera_type,
            brightness=brightness
        )
        
        with self.lock:
            if camera_type == 'wide_angle':
                self.wide_buffer.append(timestamped)
                self.photo_buffer.add(frame, timestamped.timestamp, timestamped.captured_at, sequence)
            elif camera_type == 'plate':
                self.plate_buffer.append(timestamped)
            else:
                logger.warning(f"Unknown camera type: {camera_type}")
            self.changed.notify_all()
    
    def _cleanup_old_frames(self):
        """Remove frames older than max age (called with lock held)"""
        current_time = time.monotonic()
        
        # Clean wide buffer
        while self.wide_buffer and (current_time - self.wide_buffer[0].captured_at) > BUFFER_MAX_AGE_SECONDS:
            self.wide_buffer.popleft()
            self.stats['dropped_old_frames'] += 1
        
        # Clean plate buffer
        while self.plate_buffer and (current_time - self.plate_buffer[0].captured_at) > BUFFER_MAX_AGE_SECONDS:
            self.plate_buffer.popleft()
            self.stats['dropped_old_frames'] += 1
    
    def get_synchronized_pair(self, timeout: float = 0.1) -> Optional[FramePair]:
        """
        Get next synchronized frame pair
        
        Args:
            timeout: How long to wait for synchronized frames (seconds)
        
        Returns:
            FramePair if frames are available, None otherwise
            
        Note:
            Returns pair with only wide_frame if plate camera fails (graceful degradation)
        """
        start_time = time.monotonic()
        
        while (time.monotonic() - start_time) < timeout:
            with self.lock:
                self._cleanup_old_frames()
                
                # Need at least one wide-angle frame
                if not self.wide_buffer:
                    self.changed.wait(max(0, timeout - (time.monotonic() - start_time)))
                    continue
                
                # Get newest wide-angle frame
                wide_frame = self.wide_buffer[-1]
                
                # Try to find matching plate frame
                plate_frame = self._find_matching_frame(wide_frame.captured_at, self.plate_buffer)
                info = dict(captured_at=wide_frame.captured_at, sequence=wide_frame.sequence
                            if wide_frame.sequence is not None else wide_frame.captured_at)
                
                if plate_frame:
                    # Perfect synchronization
                    pair = FramePair(
                        wide_frame=wide_frame.frame.copy(),
                        plate_frame=plate_frame.frame.copy(),
                        timestamp=wide_frame.timestamp,
                        camera_info=info,
                        photo_buffer=self.photo_buffer,
                        wide_brightness=wide_frame.brightness,
                        plate_brightness=plate_frame.brightness,
                        is_synchronized=True
                    )
                    
                    # Remove used frames from buffers
                    self.wide_buffer.clear()
                    # Dataclass equality on different numpy images is ambiguous.
                    while self.plate_buffer.popleft() is not plate_frame:
                        pass
                    
                    self.stats['pairs_created'] += 1
                    logger.debug(f"Synchronized pair created (diff: {abs(wide_frame.timestamp - plate_frame.timestamp)*1000:.1f}ms)")
                    return pair
                
                else:
                    # No matching plate frame - graceful degradation
                    # Continue with wide-angle only if plate is unavailable
                    if len(self.plate_buffer) == 0 or wide_frame.age() > self.sync_tolerance:
                        pair = FramePair(
                            wide_frame=wide_frame.frame.copy(),
                            plate_frame=None,
                            timestamp=wide_frame.timestamp,
                            camera_info=info,
                            photo_buffer=self.photo_buffer,
                            wide_brightness=wide_frame.brightness,
                            is_synchronized=False
                        )
                        
                        self.wide_buffer.clear()
                        self.stats['wide_only'] += 1
                        logger.warning(f"Frame pair with wide-angle only (plate camera unavailable)")
                        return pair
            
            time.sleep(0.01)  # Small delay before retry
        
        # Timeout - no synchronized frames available
        with self.lock:
            self.stats['sync_failures'] += 1
        return None
    
    def _find_matching_frame(self, target_timestamp: float, buffer: deque) -> Optional[TimestampedFrame]:
        """
        Find frame in buffer closest to target timestamp (within tolerance)
        
        Args:
            target_timestamp: Timestamp to match
            buffer: Buffer to search
        
        Returns:
            Matching frame or None
        """
        if not buffer:
            return None
        
        best_match = None
        best_diff = float('inf')
        
        for frame in buffer:
            time_diff = abs(frame.captured_at - target_timestamp)
            
            if time_diff <= self.sync_tolerance and time_diff < best_diff:
                best_match = frame
                best_diff = time_diff
        
        return best_match
    
    def get_stats(self) -> Dict:
        """Get synchronization statistics"""
        with self.lock:
            return {
                **self.stats,
                'wide_buffer_size': len(self.wide_buffer),
                'plate_buffer_size': len(self.plate_buffer),
                'sync_rate': self.stats['pairs_created'] / max(1, self.stats['pairs_created'] + self.stats['wide_only'] + self.stats['sync_failures'])
            }
    
    def reset_stats(self):
        """Reset statistics"""
        with self.lock:
            self.stats = {
                'pairs_created': 0,
                'wide_only': 0,
                'sync_failures': 0,
                'dropped_old_frames': 0
            }


# Singleton instance
_synchronizer = None

def get_synchronizer() -> FrameSynchronizer:
    """Get singleton frame synchronizer"""
    global _synchronizer
    if _synchronizer is None:
        _synchronizer = FrameSynchronizer()
    return _synchronizer


# Testing
if __name__ == '__main__':
    print("Testing Frame Synchronization Module...")
    print("=" * 60)
    
    sync = FrameSynchronizer(sync_tolerance_ms=100)
    
    # Simulate frames from both cameras
    import cv2
    
    # Test 1: Perfect synchronization
    print("\nTest 1: Perfect synchronization (same timestamp)")
    wide = np.zeros((480, 640, 3), dtype=np.uint8)
    plate = np.zeros((480, 640, 3), dtype=np.uint8)
    
    sync.add_frame(wide, 'wide_angle', brightness=120.0)
    sync.add_frame(plate, 'plate', brightness=100.0)
    
    pair = sync.get_synchronized_pair(timeout=0.5)
    if pair and pair.has_both_cameras:
        print("  ✓ Synchronized pair created")
        print(f"    Wide brightness: {pair.wide_brightness}")
        print(f"    Plate brightness: {pair.plate_brightness}")
    else:
        print("  ✗ Failed to create pair")
    
    # Test 2: Graceful degradation (plate camera missing)
    print("\nTest 2: Graceful degradation (no plate camera)")
    sync.add_frame(wide, 'wide_angle', brightness=125.0)
    time.sleep(0.15)  # Wait longer than tolerance
    
    pair = sync.get_synchronized_pair(timeout=0.5)
    if pair and not pair.has_both_cameras:
        print("  ✓ Wide-angle only pair created (graceful degradation)")
    else:
        print("  ✗ Unexpected result")
    
    # Test 3: Statistics
    print("\nTest 3: Statistics")
    stats = sync.get_stats()
    print(f"  Pairs created: {stats['pairs_created']}")
    print(f"  Wide-only: {stats['wide_only']}")
    print(f"  Sync rate: {stats['sync_rate']:.2%}")
    
    print("\n" + "=" * 60)
    print("Frame synchronization test complete!")


class LatestFrames:
    """Round-robin camera queue with a shallow, bounded history per feed.

    A deep history is not a buffer: when inference is slower than capture the
    worker falls further behind and analyzes frames that the dashboard has
    already replaced. Keeping only the newest samples bounds end-to-end lag
    and the dropped counter makes the discarded work explicit.
    """

    def __init__(self, maxsize=10, history_size=1):
        self.frames = OrderedDict()
        self.maxsize = maxsize
        self.history_size = max(1, int(history_size))
        self.ready = threading.Condition()
        self.received = 0
        self.dropped = 0
        self.reasons = Counter()
        self.by_camera = OrderedDict()
        self.peak = 0

    def put_nowait(self, pair):
        from queue import Full
        key = pair.camera_info.get('camera_id', 'legacy')
        with self.ready:
            if key not in self.frames and len(self.frames) >= self.maxsize:
                self._discard(key, 'capacity')
                raise Full
            history = self.frames.setdefault(key, deque())
            generation = pair.camera_info.get('generation')
            previous = history[-1].camera_info.get('generation') if history else None
            if previous is not None and generation is not None and generation < previous:
                self._discard(key, 'generation')
                return
            if history and previous != generation:
                while history:
                    self._drop(history, 'generation')
            while len(history) >= self.history_size:
                self._drop(history, 'overflow')
            pair.camera_info['queued_at'] = time.monotonic()
            history.append(pair)
            self.received += 1
            # Keep at least one frame even for very large sensors.
            while len(history) > 1 and sum(p.wide_frame.nbytes for p in history) > 48 * 1024 ** 2:
                self._drop(history, 'memory')
            self.peak = max(self.peak, sum(map(len, self.frames.values())))
            self.ready.notify()

    def _discard(self, key, reason):
        self.dropped += 1
        self.reasons[reason] += 1
        self.by_camera.setdefault(key, Counter())[reason] += 1
        self.by_camera.move_to_end(key)
        if len(self.by_camera) > max(64, self.maxsize):
            self.by_camera.popitem(last=False)

    def _drop(self, history, reason):
        self._discard(history.popleft().camera_info.get('camera_id', 'legacy'), reason)

    def discard(self, pair, reason):
        """Account for a dequeued sample that cannot enter live inference."""
        with self.ready:
            self._discard(pair.camera_info.get('camera_id', 'legacy'), reason)

    def metrics(self):
        with self.ready:
            return {
                'received': self.received,
                'dropped': self.dropped,
                'queued': sum(len(history) for history in self.frames.values()),
                'cameras': len(self.frames),
                'depth': self.history_size,
                'peak': self.peak,
                'capacity': self.maxsize * self.history_size,
                'drop_reasons': dict(self.reasons),
                'by_camera': {key: {'queued': len(self.frames.get(key, ())),
                                    'drop_reasons': dict(self.by_camera.get(key, {}))}
                              for key in self.frames.keys() | self.by_camera.keys()},
            }

    def get(self, timeout=None):
        from queue import Empty
        with self.ready:
            if not self.ready.wait_for(lambda: bool(self.frames), timeout):
                raise Empty
            key, history = self.frames.popitem(last=False)
            pair = history.popleft()
            if history:
                self.frames[key] = history
            return pair

    def get_nowait(self):
        return self.get(0)

    def pending_cameras(self):
        with self.ready:
            return set(self.frames)

    def qsize(self):
        with self.ready:
            return sum(len(history) for history in self.frames.values())

    def empty(self):
        return self.qsize() == 0
