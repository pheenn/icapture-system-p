"""Export tracked video and clean rider evidence from measured source frames."""
from contextlib import contextmanager, ExitStack
from html import escape
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import cv2

from modules.display_tracker import DisplayTimeline
from modules.rider_photos import write_review_photos


# OpenCV uses BGR.
LABELS = {
    'motorcycle': ('Motorcycle', (255, 180, 64)),
    'checking': ('Checking', (64, 209, 255)),
    'with_helmet': ('Helmet', (142, 225, 81)),
    'no_helmet': ('No helmet', (76, 80, 255)),
    'improper_helmet': ('Improper helmet', (72, 140, 255)),
}
INK = (36, 25, 12)


def draw_boxes(frame, boxes):
    """Draw on a copy so model inputs, optical flow and saved evidence stay clean."""
    image = frame.copy()
    height, width = image.shape[:2]
    scale = max(.45, min(width / 1500, height / 950))
    pen = max(1, round(scale * 2))
    font = cv2.FONT_HERSHEY_SIMPLEX
    for box in boxes:
        name, color = LABELS[box['class_name']]
        label = name
        if box.get('measured', True) and box['class_name'] != 'checking':
            label += f" {box['confidence']:.0%}"
        x, y, right, bottom = (round(value) for value in box['bbox'])
        cv2.rectangle(image, (x, y), (right, bottom), INK, pen + 4)
        cv2.rectangle(image, (x, y), (right, bottom), color, pen + 1)
        (tw, th), baseline = cv2.getTextSize(label, font, scale, pen)
        left = max(0, min(x, width - tw - 12))
        top = max(0, y - th - baseline - 10)
        cv2.rectangle(image, (left, top), (left + tw + 12, top + th + baseline + 10), color, -1)
        cv2.putText(image, label, (left + 6, top + th + 5), font, scale, INK, pen, cv2.LINE_AA)
    return image


def annotate(pair, boxes, status):
    image = draw_boxes(pair.wide_frame, boxes)
    height, width = image.shape[:2]
    scale = max(.45, min(width / 1500, height / 950))
    pen = max(1, round(scale * 2))
    font = cv2.FONT_HERSHEY_SIMPLEX
    caption = f'iCapture   /   {pair.timestamp:.3f} s   /   {status}'
    bar = round(54 * scale) + 12
    image = cv2.copyMakeBorder(image, 0, bar, 0, 0, cv2.BORDER_CONSTANT, value=INK)
    tw = cv2.getTextSize(caption, font, scale, pen)[0][0]
    cv2.putText(image, caption, (10, height + round(.68 * bar)), font,
                scale * min(1, max(1, width - 20) / tw), (246, 248, 250), pen, cv2.LINE_AA)
    return image


@contextmanager
def export_review(folder):
    """Publish the new folder only after inference and video encoding both succeed."""
    if folder.exists():
        raise FileExistsError(f'Choose a new review folder. This one already exists: {folder}')
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        staging = Path(tmp) / 'review'
        staging.mkdir()
        with ExitStack() as resources:
            review = Review(staging, resources)
            yield review
        if review.encoder.returncode or not (staging / 'review.mp4').stat().st_size:
            raise RuntimeError('Video encoding failed. Check available disk space.')
        staging.rename(folder)


class Review:
    def __init__(self, folder, resources):
        self.folder = folder
        self.resources = resources
        self.encoder = None
        self.photos = 0
        self.timeline = DisplayTimeline()

    def observe(self, pair, stage, observations):
        self.timeline.observe(pair.wide_frame, pair.camera_info['sequence'], pair.timestamp, stage, observations)

    def write_frame(self, pair, fps):
        boxes = self.timeline.advance(pair.wide_frame, pair.camera_info['sequence'], pair.timestamp)
        frame = annotate(pair, boxes, 'Tracked preview')
        if self.encoder is None:
            try:
                from imageio_ffmpeg import get_ffmpeg_exe
            except ImportError as exc:
                raise RuntimeError('Install the updated backend/requirements.txt for MP4 export') from exc
            height, width = frame.shape[:2]
            self.encoder = self.resources.enter_context(subprocess.Popen([
                get_ffmpeg_exe(), '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24',
                '-s', f'{width}x{height}', '-framerate', str(fps), '-i', 'pipe:0',
                '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2', '-c:v', 'libx264',
                '-preset', 'veryfast', '-threads', '2', '-crf', '18', '-pix_fmt', 'yuv420p',
                '-movflags', '+faststart', str(self.folder / 'review.mp4'),
            ], stdin=subprocess.PIPE))
        self.encoder.stdin.write(frame.tobytes())

    def save_evidence(self, evidence, head):
        self.photos += 1
        return write_review_photos(self.folder, f'alert-{self.photos:03d}', evidence, head)

    def save_report(self, report):
        (self.folder / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        alerts = report['alerts']
        cards = []
        for alert in alerts:
            name = LABELS[alert['type']][0]
            links = []
            for n, photo in enumerate(alert['photos'], 1):
                label = 'Nearby frame' if photo.get('context_only') else f'Photo {n}'
                if photo.get('selected_for_clarity'):
                    label = 'Selected for clarity'
                elif photo.get('original_detection'):
                    label = 'Original detection'
                image = escape(photo['image'])
                links.append(f'<a href="{image}"><img src="{image}" alt="{label}">'
                             f'{label} · {photo["evidence_seconds"]:.2f} s</a>')
            views = ''.join(links)
            cards.append(f'''<article><h3>{name} · {alert['confidence']:.1%}</h3>{views}
                <p>Flagged at {alert['confirmed_seconds']:.3f} s</p>
                <small>Track {escape(alert['track'])}</small></article>''')
        template = Path(__file__).with_name('review.html').read_text(encoding='utf-8')
        html = template.format(
            samples=report['sampled_frames'], speed=report['processing_fps'],
            title=f"{len(alerts)} alert{'s' if len(alerts) != 1 else ''} for review",
            cards=''.join(cards) or '<p>No alerts. Check the footage for missed riders.</p>',
        )
        (self.folder / 'index.html').write_text(html, encoding='utf-8')
