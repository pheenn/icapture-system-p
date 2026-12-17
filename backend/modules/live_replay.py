"""One-shot, loopback-only RTSP tests. Never register a camera or enqueue a live review."""
from contextlib import contextmanager, ExitStack
from fractions import Fraction
from hashlib import file_digest
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

import av
import imageio_ffmpeg

from config import BASE_DIR, PERFORMANCE_CONFIG
from utils.run_metadata import RunMetadata
from modules.footage_player import AlertSink, InvalidVideo, check_cancel, export_video
from modules.frame_analysis import analyze_frame, local_photo_verifier, model_problem
from modules.frame_sync import FramePair
from modules.ip_camera_manager import IPCameraManager, RTSPCameraWorker
from modules.replay_plates import ReplayPlates
from modules.rider_pipeline import RiderPipeline

LOG = logging.getLogger(__name__)
CAMERA_DIR = BASE_DIR / 'local' / 'camera-test'
FPS = 12
# OpenCV probes the stream before returning frames. Send keyframes before
# starting the recording clock, and keep them out of the AI and evidence.
PREROLL = 3 * FPS
READER_TIMEOUT = 18


MEDIAMTX_VERSION = '1.22.1'
MEDIAMTX_WINDOWS_SHA256 = 'ea4990b3082ac4fef9c1aca21f4da1933de9ef1816412c71f9c79812ebed2c7e'


def mediamtx_binary():
    bundled = CAMERA_DIR / ('mediamtx.exe' if os.name == 'nt' else 'mediamtx')
    if os.name == 'nt' and bundled.is_file():
        with bundled.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != MEDIAMTX_WINDOWS_SHA256:
                raise RuntimeError(f'Unexpected bundled MediaMTX. Verify version {MEDIAMTX_VERSION} for Windows x64.')
    binary = str(bundled) if bundled.is_file() else shutil.which('mediamtx')
    if not binary:
        raise RuntimeError('MediaMTX is missing. Place it in local/camera-test and try again.')
    return binary


@contextmanager
def child(command, **kwargs):
    """Only release the private child created by this run."""
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), **kwargs) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def prepare(source, target, stop, start=0, duration=None, *, crf=18):
    # No shell, URLs, playlists, external tracks or file names from the browser.
    # Pre-encode before connecting so transcoding never competes with live AI.
    clock = f'setpts=PTS-STARTPTS-{start:.6f}/TB,fps={FPS}:start_time=0'
    if duration is not None:
        clock += f',trim=duration={duration:.6f}'
    args = [imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-v', 'error', '-xerror',
            '-protocol_whitelist', 'file', '-format_whitelist', 'mov,avi,matroska,webm',
            '-threads', '2', '-i', str(source), '-map', '0:v:0', '-an', '-sn', '-dn',
            '-vf', f"{clock},scale='min(iw,1280)':'min(ih,720)':"
                   "force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
            '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-crf', str(crf),
            '-pix_fmt', 'yuv420p', '-bf', '0', '-g', str(FPS), '-f', 'mp4', str(target)]
    with child(args, stdout=subprocess.DEVNULL) as proc:
        while proc.poll() is None:
            stop.wait(.1)
            check_cancel(stop)
        if proc.returncode:
            raise InvalidVideo('Could not prepare this video. Check the file and available disk space.')
    with av.open(str(target)) as video:
        count = video.streams.video[0].frames if video.streams.video else 0
    if not count:
        raise InvalidVideo('No playable frames were found.')
    return count


def wait_until(stop, ready, seconds, message):
    limit = time.monotonic() + seconds
    while not ready():
        check_cancel(stop)
        if time.monotonic() >= limit:
            raise RuntimeError(message)
        stop.wait(.05)


@contextmanager
def relay(binary, folder, keys, stop):
    # A dedicated port and random path prevent other iCapture servers watching
    # the old /test registration from treating this replay as roadside traffic.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with TemporaryDirectory(dir=folder) as temp:
        config = Path(temp) / 'mediamtx.yml'
        # MediaMTX otherwise removes an idle publisher after 10 s, while a
        # Windows OpenCV reader can still be waiting for its turn to open.
        config.write_text(f'rtspAddress: 127.0.0.1:{port}\nrtspTransports: [tcp]\n'
                          f'readTimeout: {READER_TIMEOUT + 5}s\n'
                          'rtmp: false\nhls: false\nwebrtc: false\nsrt: false\nmoq: false\n'
                          'paths:\n' + ''.join(f'  {key}:\n' for key in keys), encoding='ascii')
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('MTX_')}
        log = Path(temp) / 'session.log'
        with log.open('wb') as output, child([binary, str(config)], cwd=temp, env=env,
                                             stdout=output) as proc:
            def logged(text, count=1):
                if proc.poll() is not None:
                    raise RuntimeError('MediaMTX could not start. Check the local camera installation.')
                return log.read_bytes().count(text) >= count

            wait_until(stop, lambda: logged(f'127.0.0.1:{port}'.encode()), 6,
                       'MediaMTX did not start in time.')
            yield port, lambda readers: logged(b'is reading from path', readers)


class ReplayCamera(RTSPCameraWorker):
    """The normal RTSP reader and renderer, with clip-relative photo timestamps."""

    def __init__(self, port, key, count, *, partner_of=None):
        super().__init__(dict(camera_id=key, pair_id=partner_of or key, location='Replay Test',
                              camera_type='plate' if partner_of else 'wide_angle', ip_address='127.0.0.1',
                              rtsp_port=port, rtsp_path=key, stream_url='managed_rtsp'))
        self.preroll = None
        self.received = 0
        self.count = count
        self.complete = Event()
        self.track_preview = not partner_of

    def _publish_frame(self, frame):
        index = self.received
        self.received += 1
        if self.preroll is None or index < self.preroll:
            return
        index -= self.preroll
        if index < self.count:
            super()._publish_frame(frame, media_time=index / FPS)
        if index + 1 == self.count:
            self.complete.set()


def _publisher(stack, source, camera):
    video = stack.enter_context(av.open(str(source)))
    output = stack.enter_context(av.open(
            camera._url(), mode='w', format='rtsp', timeout=(5, 5),
            options={'rtsp_transport': 'tcp', 'pkt_size': '1400'}))
    track = video.streams.video[0]
    stream = output.add_stream_from_template(track)
    output.start_encoding()
    packets = (packet for packet in video.demux(track) if packet.dts is not None)
    first = next(packets)
    keyframe = bytes(first)
    clock = Fraction(1, FPS)

    def send(index, i=None):
        if i is None or i >= camera.count:
            packet = av.Packet(keyframe)
        else:
            packet = first if i == 0 else next(packets)
        packet.stream = stream
        packet.time_base = clock
        packet.pts = packet.dts = index
        packet.duration = 1
        output.mux(packet)
    return send


def publish(feeds, count, connected, stop, done):
    """One clock and one packet per feed per tick, after every reader has joined."""
    with ExitStack() as stack:
        senders = []
        # OpenCV serializes FFmpeg opens on Windows. Finish probing one
        # reader before opening the next, with the replay clock still stopped.
        sent = [0] * len(feeds)
        def warmup(readers):
            for j in range(readers):
                senders[j](sent[j])
                sent[j] += 1

        for index, (path, camera) in enumerate(feeds):
            if done.is_set() or stop.is_set():
                return
            # The second publisher must not spend its timeout budget waiting
            # for the first camera to open and finish probing.
            senders.append(_publisher(stack, path, camera))
            camera.start(heartbeat=False)
            deadline = time.monotonic() + READER_TIMEOUT
            while not connected(index+1):
                if time.monotonic() >= deadline:
                    raise RuntimeError('A replay camera could not connect to MediaMTX.')
                if done.wait(.05) or stop.is_set():
                    return
                # A registered offline camera may hold OpenCV's open lock.
                # Keep the readers already connected from timing out meanwhile.
                warmup(index)
            for _ in range(PREROLL):
                if done.wait(.035):
                    return
                warmup(index+1)
        for (_, camera), total in zip(feeds, sent):
            camera.preroll = total
        start = time.monotonic()
        # Extra keyframes drain both decoders and never reach preview or AI.
        for i in range(count + FPS):
            if done.wait(max(0, start + i / FPS - time.monotonic())):
                return
            for (_, camera), send in zip(feeds, senders):
                send(camera.preroll + i, i)
        if any(not camera.complete.is_set() for _, camera in feeds):
            raise RuntimeError('The RTSP stream ended early. Try the replay again.')
        # Keep the RTSP sessions healthy while the last OCR request finishes.
        while not done.wait(1 / FPS):
            i += 1
            for (_, camera), send in zip(feeds, senders):
                send(camera.preroll + i)


@contextmanager
def connected_camera(binary, folder, key, count, stop, dual=False):
    keys = [key, key + '-plate'] if dual else [key]
    with relay(binary, folder, keys, stop) as (port, connected):
        camera = ReplayCamera(port, key, count)
        plate = ReplayCamera(port, keys[1], count, partner_of=key) if dual else None
        feeds = [(folder / 'source', camera)]
        if plate:
            feeds.append((folder / 'plate-source', plate))
        manager = IPCameraManager(PERFORMANCE_CONFIG['processing_fps'])
        for _, worker in feeds:
            manager.workers[worker.camera['camera_id']] = worker
        done = Event()
        errors = []

        def sender():
            try:
                publish(feeds, count, connected, stop, done)
            except Exception as exc:
                if not done.is_set() and not stop.is_set():
                    LOG.exception('Replay stream failed')
                    errors.append(exc)

        worker = Thread(target=sender, name='replay-publisher', daemon=True)
        worker.start()
        try:
            def check():
                check_cancel(stop)
                if errors:
                    raise RuntimeError('The replay stream stopped. Check MediaMTX and try again.') from errors[0]
                if any(c.decode_failures or c.preview_failures or c.lag_reconnects or c.open_failures
                       or c.skipped_backlog_frames for _, c in feeds):
                    raise RuntimeError('The test camera lost its feed. Try the replay again.')
                return all(c.frame_sequence > 0 for _, c in feeds)

            wait_until(stop, check, (READER_TIMEOUT + 4)*len(feeds), 'Timed out waiting for the replay camera.')
            yield manager, camera, plate, check
        finally:
            # Let any in-flight RTSP read finish a whole packet before
            # closing the publisher. No further frames reach the test UI.
            try:
                if not all(c.complete.is_set() for _, c in feeds):
                    done.set()
                manager.stop_all()
            finally:
                done.set()
                worker.join(6)


def run_live_replay(key, folder, stop, factory, store, update, progress, show_camera):
    binary = mediamtx_binary()
    dual = progress.get('dual', False)
    if dual:
        update('preparing', 'Aligning the helmet and plate videos')
        # Preserve fine strokes on a small moving plate through transcoding.
        counts = [prepare(folder / (prefix + 'recording'), folder / (prefix + 'source'), stop,
                          progress[role + '_start'], progress['duration'], crf=17 if role == 'plate' else 18)
                  for prefix, role in (('', 'helmet'), ('plate-', 'plate'))]
        count = min(counts)
        if count < 1 or min(progress['helmet_time'], progress['plate_time']) >= count / FPS + 1 / FPS:
            raise InvalidVideo('The sync event must be inside both videos. Check the two timestamps.')
    else:
        count = prepare(folder / 'recording', folder / 'source', stop)
    progress.update(duration=count/FPS, seconds=0, decoded=0, analyzed=0, alerts=0, skipped=0)
    update('preparing', 'Loading helmet and motorcycle detectors')
    helmet, gate = factory()
    problem = model_problem(helmet, gate)
    if problem:
        raise RuntimeError(problem)
    check_cancel(stop)
    run = RunMetadata(helmet, gate, fps=PERFORMANCE_CONFIG['processing_fps'])
    progress.update(models=True, helmet_backend=getattr(helmet, 'backend', None),
                    motorcycle_backend=getattr(gate, 'backend', None))
    update('preparing', 'Connecting both test cameras' if dual else 'Connecting the local test camera')
    with ExitStack() as stack:
        manager, camera, plate, check = stack.enter_context(connected_camera(binary, folder, key, count, stop, dual))
        times = stack.enter_context((folder / 'samples.jsonl').open('w', encoding='ascii'))
        overlays = stack.enter_context((folder / 'overlays.jsonl').open('w', encoding='utf-8'))
        paired = ReplayPlates(plate, stop) if plate else None
        if paired:
            stack.callback(paired.close)
        sink = AlertSink(key, folder, store, paired)
        def publish_stage(pair, stage, observations):
            manager.publish_observations(pair, stage, observations)
            overlays.write(json.dumps(dict(sequence=pair.camera_info['sequence'], seconds=pair.timestamp,
                                           stage=stage, observations=observations)) + '\n')

        pipeline = RiderPipeline(gate, publish=publish_stage, verify_heads=local_photo_verifier(helmet))
        show_camera(camera, plate)
        playing = 'Playing both cameras in sync' if dual else 'Playing once through the test camera'
        update('running', playing)
        started = time.monotonic()
        try:
            while True:
                check()
                samples = manager.paired_ai_frames()
                if not samples:
                    if camera.complete.is_set() and (not plate or plate.complete.is_set()):
                        break
                    if time.monotonic() - started > progress['duration'] + 10:
                        raise RuntimeError('The replay camera stopped sending frames.')
                    stop.wait(.01)
                    continue
                frame, _, _, info, _ = samples[0]
                if not manager.begin_analysis(info):
                    continue
                pair = FramePair(frame, None, info['timestamp'], camera_info=info,
                                 photo_buffer=manager.photo_buffer_for(info))
                decision = analyze_frame(pair, helmet, pipeline)
                alerts = []
                manager.finish_analysis(info, decision.reason, lambda: alerts.extend(decision.alerts))
                for evidence, head in alerts:
                    sink.accept(evidence, head, pair.timestamp)
                progress['analyzed'] += 1
                run.sample(pair.timestamp)
                times.write(json.dumps(float(pair.timestamp)) + '\n')
                progress.update(decoded=camera.frame_sequence, seconds=camera.frame_sequence/FPS,
                                helmet_backend=getattr(helmet, 'backend', None),
                                motorcycle_backend=getattr(gate, 'backend', None),
                                analyzed_seconds=pair.timestamp, alerts=sink.count, result=decision.reason,
                                analysis_fps=round(progress['analyzed']/max(.25, time.monotonic()-started), 1))
                if plate:
                    progress['plate_decoded'] = plate.frame_sequence
                update('running', playing)
            for evidence, head in pipeline.finish_reviews(key):
                sink.accept(evidence, head, progress['duration'])
            check()
            if not progress['analyzed'] or not camera.encoded_frames or (plate and not plate.encoded_frames):
                raise InvalidVideo('No camera preview or helmet checks were completed.')
            progress.update(seconds=count/FPS, decoded=count, decoded_ok=True, inference_ok=True,
                            alerts=sink.count, skipped=max(0, round(count/FPS*PERFORMANCE_CONFIG['processing_fps'])
                                                         - progress['analyzed']))
            if paired:
                progress['plate_decoded'] = plate.frame_sequence
                update('exporting', 'Completing plate checks for flagged riders')
                progress['plate_crops'] = paired.finish(key, folder, store)
        finally:
            show_camera(None)
            pipeline.reset_run()
    check_cancel(stop)
    update('exporting', 'Playback finished. Saving your test review.')
    export_video(folder, stop, paired_frames=count if dual else None)
    progress['runtime'] = run.report({'skipped': progress['skipped']})
    progress['export_ok'] = True
