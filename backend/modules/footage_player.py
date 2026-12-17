"""Play a file on its presentation clock. Capture and inference run independently."""
from collections import deque
from contextlib import contextmanager, nullcontext
from fractions import Fraction
import json
import math
from threading import Condition, Event, Thread
import time

import av
import cv2

from config import PERFORMANCE_CONFIG, PLATE_DETECTION_CONFIG
from utils.run_metadata import RunMetadata
from modules.plate_recognition import get_recognizer, motorcycle_views
from modules.display_tracker import DisplayTimeline
from modules.frame_sync import FramePair, PhotoBuffer
from modules.frame_analysis import analyze_frame, local_photo_verifier, model_problem, pending_candidate
from modules.replay_review import draw_boxes
from modules.rider_photos import write_review_photos
from modules.rider_pipeline import RiderPipeline
from modules.violation_logic import ViolationRepository, get_violation_manager
from utils.logger import get_logger

logger = get_logger('footage_player')


class InvalidVideo(ValueError):
    pass


class Cancelled(Exception):
    pass


def check_cancel(stop):
    if stop.is_set():
        raise Cancelled()


@contextmanager
def open_video(path):
    # Restrict the file decoder to local, self-contained video containers.
    with path.open('rb') as data, av.open(data, options={
        'format_whitelist': 'avi,mov,matroska,webm', 'protocol_whitelist': 'pipe'
    }) as container:
        if not container.streams.video:
            raise InvalidVideo('This file has no video track.')
        stream = container.streams.video[0]
        stream.thread_count = 2
        if not (0 < stream.width <= 4096 and 0 < stream.height <= 4096):
            raise InvalidVideo('Choose a video with dimensions up to 4096 pixels per side.')
        yield container, stream


def duration_of(stream):
    return float(stream.duration * stream.time_base) if stream.duration else None


def frame_duration(frame, stream):
    if frame.duration:
        return float(frame.duration * frame.time_base)
    return 1 / float(stream.average_rate or 25)


def inspect_video(path):
    try:
        with open_video(path) as (container, stream):
            first = next(container.decode(stream), None)
            if first is None or first.pts is None or first.is_corrupt:
                raise InvalidVideo('No readable, timestamped video frames were found.')
            return duration_of(stream)
    except (av.FFmpegError, EOFError) as exc:
        raise InvalidVideo('Cannot decode this recording. Choose a readable MP4, MOV, AVI or MKV video.') from exc


def video_frames(container, stream):
    first = previous = None
    count, frame_end = 0, 0
    for frame in container.decode(stream):
        if frame.pts is None or frame.is_corrupt:
            raise InvalidVideo('The recording contains a damaged frame or missing timestamp.')
        if first is None:
            first = frame.time
        seconds = frame.time - first
        if previous is not None and seconds <= previous:
            raise InvalidVideo('The recording contains overlapping video timestamps.')
        count += 1
        frame_end = seconds + frame_duration(frame, stream)
        yield count, seconds, frame
        previous = seconds
    duration = duration_of(stream)
    if not count or (stream.frames and count < stream.frames) or (
            duration and duration - frame_end > max(.3, 2 / float(stream.average_rate or 25))):
        raise InvalidVideo('The recording ended before the video track was fully decoded.')


def preview_frame(frame):
    h, w = frame.shape[:2]
    scale = 832 / max(h, w)
    if scale >= 1:
        return frame
    return cv2.resize(frame, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)


def preview_jpeg(frame):
    ok, jpg = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
    if not ok:
        raise OSError('Could not encode the preview.')
    return jpg.tobytes()


class CameraPlayback:
    def __init__(self, key, path, stop, preview, progress):
        self.key, self.path, self.stop = key, path, stop
        self.preview, self.progress = preview, progress
        self.done = Event()
        self.error = None
        self.sampled = 0
        self.origin = time.monotonic()
        self.preview_ready = Condition()
        self.preview_stages = deque(maxlen=64)
        self.last_preview = None
        self.preview_finished = False
        self.preview_error = None

    def present(self, frame, seq, seconds):
        frame = preview_frame(frame)
        jpeg = preview_jpeg(frame)
        self.preview('preview.jpg', jpeg)
        with self.preview_ready:
            self.last_preview = frame, seq, seconds, jpeg
            self.preview_ready.notify()

    def observe(self, pair, stage, observations):
        with self.preview_ready:
            self.preview_stages.append((pair, stage, observations))
            self.preview_ready.notify()

    def render_preview(self):
        """Render from the latest picture without holding the producer lock during flow or encoding."""
        timeline = DisplayTimeline()
        previous_sequence = 0
        previous_boxes = None
        try:
            while True:
                with self.preview_ready:
                    self.preview_ready.wait_for(lambda: self.preview_finished or (
                        self.last_preview is not None and (
                            self.last_preview[1] != previous_sequence or self.preview_stages)))
                    if self.stop.is_set():
                        return
                    latest = self.last_preview
                    stages = list(self.preview_stages)
                    self.preview_stages.clear()
                    if self.preview_finished and (latest is None or (
                            latest[1] == previous_sequence and not stages)):
                        return
                for pair, stage, observations in stages:
                    timeline.observe(pair.wide_frame, pair.camera_info['sequence'],
                                     pair.timestamp, stage, observations)
                frame, seq, seconds, original = latest
                boxes = timeline.advance(frame, seq, seconds)
                if seq != previous_sequence or boxes != previous_boxes:
                    jpeg = preview_jpeg(draw_boxes(frame, boxes)) if boxes else original
                    self.preview('analysis.jpg', jpeg)
                    previous_sequence, previous_boxes = seq, boxes
        except Exception as exc:
            self.preview_error = exc

    def finish_preview(self):
        with self.preview_ready:
            self.preview_finished = True
            self.preview_ready.notify()

    def capture(self):
        try:
            with open_video(self.path) as (container, stream):
                next_sample = next_preview = 0
                fps = PERFORMANCE_CONFIG['processing_fps']
                preview_fps = PERFORMANCE_CONFIG['preview_fps']
                for seq, seconds, raw in video_frames(container, stream):
                    self.stop.wait(max(0, self.origin + seconds - time.monotonic()))
                    check_cancel(self.stop)
                    self.progress.update(decoded=seq, seconds=seconds)
                    sample = seconds + 1e-6 >= next_sample
                    preview_due = seconds + 1e-6 >= next_preview
                    if sample:
                        self.sampled += 1
                        next_sample = (math.floor(seconds * fps + 1e-6) + 1) / fps
                    if preview_due:
                        self.present(raw.to_ndarray(format='bgr24'), seq, seconds)
                        next_preview = (math.floor(seconds * preview_fps + 1e-6) + 1) / preview_fps
                if self.last_preview[1] != seq:
                    self.present(raw.to_ndarray(format='bgr24'), seq, seconds)
                end = duration_of(stream) or (seconds + frame_duration(raw, stream))
                self.stop.wait(max(0, self.origin + end - time.monotonic()))
                check_cancel(self.stop)
                self.progress.update(duration=end, seconds=end)
        except av.FFmpegError:
            self.error = InvalidVideo('The recording could not be decoded completely.')
        except Exception as exc:
            self.error = exc
        finally:
            self.done.set()

    def analysis_frames(self):
        """The source file is the buffer. Inference can finish after real-time playback."""
        fps = PERFORMANCE_CONFIG['processing_fps']
        next_sample = 0
        photos = PhotoBuffer()
        with open_video(self.path) as (container, stream):
            for seq, seconds, raw in video_frames(container, stream):
                check_cancel(self.stop)
                if seconds + 1e-6 < next_sample:
                    photos.add(raw.to_ndarray(format='bgr24'), seconds, seconds, seq)
                    continue
                self.stop.wait(max(0, self.origin + seconds - time.monotonic()))
                check_cancel(self.stop)
                info = dict(camera_id=self.key, sequence=seq, captured_at=seconds)
                yield FramePair(raw.to_ndarray(format='bgr24'), None, seconds, camera_info=info,
                                photo_buffer=photos)
                next_sample = (math.floor(seconds * fps + 1e-6) + 1) / fps


class AlertSink(ViolationRepository):
    """Apply live review rules, committing only to this run's private alert table."""
    def __init__(self, key, folder, store, paired=None):
        self.key, self.folder, self.store = key, folder, store
        self.paired = paired
        self.manager = get_violation_manager(repository=self)
        self.count = 0

    def save(self, alert):
        self.store.add_alert(self.key, alert)
        self.count += 1
        return self.count

    def check_recent_violation(self, plate_number, time_window):
        # No live lookups. This run tracks riders in memory.
        return False

    def _plate(self, evidence, head):
        if not PLATE_DETECTION_CONFIG['enabled']:
            return {}
        try:
            views = motorcycle_views(evidence, head)
            if not views:
                return {}
            reader = get_recognizer()
            if reader.plate_model is None:
                return {}
            return plate_evidence(reader.recognize_best_frame(views, save_image_file=False),
                                  self.folder, self.count+1)
        except Exception:
            logger.exception('Optional plate recognition failed for a footage alert')
        return {}

    def accept(self, evidence, head, confirmed):
        detection, code = pending_candidate(self.manager, evidence, head)
        if not code:
            return
        photos = write_review_photos(self.folder, f'alert-{self.count+1}', evidence, head)
        self.manager.log_violation(dict(image=photos[0]['image'], photos=photos,
                                        camera_id=self.key, violation_type=detection.violation_type,
                                        tracking_id=detection.tracking_id, confidence=float(detection.confidence),
                                        evidence_seconds=photos[0]['evidence_seconds'], confirmed_seconds=confirmed,
                                        review_reason=head['review_reason'], blur_warning=photos[0]['blur_warning'],
                                        **({} if self.paired else self._plate(evidence, head))))
        if self.paired and PLATE_DETECTION_CONFIG['enabled']:
            self.paired.trigger(evidence, head, photos[0]['image'], self.count)


def plate_evidence(result, folder, number):
    if not result or result.get('regions_found') != 1 or result.get('plate_crop') is None:
        return {}
    name = f'alert-{number}-plate.jpg'
    ok, jpeg = cv2.imencode('.jpg', result['plate_crop'])
    if not ok:
        return {}
    (folder / name).write_bytes(jpeg.tobytes())
    return dict(plate_image=name, ocr_confidence=float(result.get('confidence', 0)),
                plate_suggestion=result.get('plate_number') if result.get('is_valid') else None)


def run_camera_test(key, folder, stop, factory, store, preview, update, progress):
    helmet, gate = factory()
    problem = model_problem(helmet, gate)
    if problem:
        raise RuntimeError(problem)
    check_cancel(stop)
    run = RunMetadata(helmet, gate)
    sink = AlertSink(key, folder, store)
    playback = CameraPlayback(key, folder / 'source', stop, preview, progress)
    progress.update(decoded=0, analyzed=0, skipped=0, seconds=0, analysis_fps=0, models=True)
    update('running', 'Playing main-camera footage')
    source = Thread(target=playback.capture, name='footage-source', daemon=True)
    renderer = Thread(target=playback.render_preview, name='footage-preview', daemon=True)
    started = time.monotonic()
    renderer.start()
    source.start()
    try:
        with ((folder / 'overlays.jsonl').open('w', encoding='utf-8') as log,
              (folder / 'samples.jsonl').open('w', encoding='ascii') as samples):
            def publish(pair, stage, observations):
                log.write(json.dumps(dict(sequence=pair.camera_info['sequence'], seconds=pair.timestamp,
                                          stage=stage, observations=observations)) + '\n')
                playback.observe(pair, stage, observations)

            pipeline = RiderPipeline(gate, publish=publish, verify_heads=local_photo_verifier(helmet))
            for pair in playback.analysis_frames():
                check_cancel(stop)
                if playback.preview_error:
                    raise playback.preview_error
                sample_started = time.monotonic()
                decision = analyze_frame(pair, helmet, pipeline)
                if decision.reason == 'Duplicate frame':
                    continue
                for evidence, head in decision.alerts:
                    sink.accept(evidence, head, pair.timestamp)
                progress['analyzed'] += 1
                run.sample(pair.timestamp)
                samples.write(json.dumps(float(pair.timestamp)) + '\n')
                progress.update(skipped=0,
                                analysis_fps=round(progress['analyzed']/max(.25, time.monotonic()-started), 2),
                                analyzed_seconds=pair.timestamp, result=decision.reason, alerts=sink.count)
                update('running', decision.reason)
                if getattr(helmet, 'device', 'cpu') == 'cpu':
                    stop.wait(max(0, 1/PERFORMANCE_CONFIG['cpu_processing_fps'] - (time.monotonic()-sample_started)))
            while not playback.done.wait(.1):
                check_cancel(stop)
            check_cancel(stop)
            if playback.error:
                raise playback.error
            for evidence, head in pipeline.finish_reviews(key):
                sink.accept(evidence, head, progress['duration'])
            progress['alerts'] = sink.count
        if playback.error:
            raise playback.error
        check_cancel(stop)
        if not progress['analyzed']:
            raise InvalidVideo('No fresh video frames reached the detectors.')
        progress.update(skipped=playback.sampled-progress['analyzed'], decoded_ok=True, inference_ok=True)
    finally:
        if not playback.done.is_set():
            stop.set()
        source.join()
        playback.finish_preview()
        renderer.join()
    if playback.preview_error:
        raise playback.preview_error
    update('exporting', 'Encoding the annotated review')
    export_video(folder, stop)
    progress['runtime'] = run.report({'skipped': progress['skipped']})
    progress['export_ok'] = True


def export_video(folder, stop, *, paired_frames=None):
    """Replay measured observations forward through every frame on the recording clock."""
    temporary = folder / 'encoding.mp4'
    timeline = DisplayTimeline()
    plate_source = open_video(folder / 'plate-source') if paired_frames else nullcontext()
    with open_video(folder / 'source') as (source, stream), plate_source as rear, (
        folder / 'overlays.jsonl').open(encoding='utf-8') as overlays, av.open(
            str(temporary), 'w', options={'movflags': '+faststart'}) as output:
        records = map(json.loads, overlays)
        current = next(records, None)
        encoder = output.add_stream('libx264', rate=stream.average_rate or 25)
        scale = min(1, 1280 / max(stream.width, stream.height))
        width = max(2, round(stream.width*scale/2)*2)
        height = max(2, round(stream.height*scale/2)*2)
        encoder.width, encoder.height = width, height
        if rear:
            plate_frames = video_frames(*rear)
            encoder.width += rear[1].width
            encoder.height = max(height, rear[1].height)
        encoder.pix_fmt = 'yuv420p'
        clock = Fraction(1, 90000)
        encoder.codec_context.time_base = clock
        encoder.codec_context.flags |= av.codec.context.Flags.frame_duration
        encoder.codec_context.max_b_frames = 0
        encoder.codec_context.thread_count = 2
        encoder.options = {'preset': 'veryfast', 'crf': '22'}
        for seq, seconds, frame in video_frames(source, stream):
            check_cancel(stop)
            if paired_frames and seq > paired_frames:
                break
            ticks = max(1, round(frame_duration(frame, stream) / clock))
            image = frame.reformat(width, height, format='bgr24').to_ndarray()
            if current and current['sequence'] == seq:
                original = (image if image.shape[:2] == (frame.height, frame.width)
                            else frame.to_ndarray(format='bgr24'))
                while current and current['sequence'] == seq:
                    timeline.observe(original, seq, current['seconds'], current['stage'], current['observations'])
                    current = next(records, None)
            boxes = timeline.advance(image, seq, seconds)
            if boxes or rear:
                if boxes:
                    image = draw_boxes(image, boxes)
                if rear:
                    _, _, plate = next(plate_frames)
                    def pad(view):
                        gap = encoder.height - view.shape[0]
                        return cv2.copyMakeBorder(view, gap//2, gap-gap//2, 0, 0, cv2.BORDER_CONSTANT)
                    image = cv2.hconcat([pad(image), pad(plate.to_ndarray(format='bgr24'))])
                frame = av.VideoFrame.from_ndarray(image, format='bgr24')
            frame = frame.reformat(encoder.width, encoder.height, format='yuv420p')
            frame.pts, frame.time_base, frame.duration = round(seconds / clock), clock, ticks
            for packet in encoder.encode(frame):
                output.mux(packet)
        for packet in encoder.encode():
            output.mux(packet)
    temporary.replace(folder / 'review.mp4')
