"""Create unobstructed evidence from measured source frames."""
from dataclasses import dataclass

import cv2
import numpy as np

from utils.image_processing import crop_with_margin


MAX_RIDER_PHOTOS = 3
CONTEXT_WINDOW_SECONDS = .35


@dataclass(frozen=True)
class RiderPhoto:
    timestamp: float
    blur_warning: bool
    jpeg: bytes
    context_only: bool = False


def rider_bounds(head):
    x, y, right, bottom = map(int, head['bbox'])
    bx, by, br, bb = map(int, head['motorcycle_match']['matched_motorcycle']['bbox'])
    return min(x, bx), min(y, by), max(right, br), max(bottom, bb)


def nearby_view(anchor, head, nearby):
    """Keep a wider view of the same camera area for comparison only."""
    if anchor.wide_frame.shape != nearby.wide_frame.shape:
        return None
    elapsed = abs(anchor.camera_info['captured_at'] - nearby.camera_info['captured_at'])
    if elapsed > CONTEXT_WINDOW_SECONDS or elapsed == 0:
        return None
    bounds = rider_bounds(head)
    original = crop_with_margin(anchor.wide_frame, bounds, .45)
    context = crop_with_margin(nearby.wide_frame, bounds, .45)
    if not context.size or np.array_equal(original, context):
        return None
    # Exclude empty views and abrupt scene changes. The image stays in the
    # camera's original coordinates and supplies no helmet classification.
    left, top, right, bottom = bounds
    x, y, x2, y2 = map(int, head['bbox'])
    center = (x + x2) // 2
    half = max(x2 - x, (right - left) // 5)
    patch = anchor.wide_frame[max(0, y):y2 + (bottom - top) // 3,
                              max(0, center - half):center + half]
    if not patch.size or patch.shape[0] > context.shape[0] or patch.shape[1] > context.shape[1]:
        return None
    ref = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    if ref.std() < 5:
        return None
    scores = cv2.matchTemplate(cv2.cvtColor(context, cv2.COLOR_BGR2GRAY), ref, cv2.TM_CCOEFF_NORMED)
    if cv2.minMaxLoc(scores)[1] < .60:
        return None
    return nearby.timestamp, context.copy()


def rider_image(pair, head):
    """Show the motorcycle and a separate close-up of its rider from the same exposure."""
    frame = pair.wide_frame
    x, y, right, bottom = map(int, head['bbox'])
    context = crop_with_margin(frame, rider_bounds(head), .15)
    detail = crop_with_margin(frame, (x, y, right, bottom), .45)
    if context.size == 0 or detail.size == 0:
        raise ValueError('Rider evidence falls outside the captured frame.')
    height, width = context.shape[:2]
    scale = min(height / detail.shape[0], max(160, width) / detail.shape[1])
    detail = cv2.resize(detail, (max(1, round(detail.shape[1] * scale)),
                                 max(1, round(detail.shape[0] * scale))), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((height, width + 6 + detail.shape[1], 3), 245, np.uint8)
    canvas[:, :width] = context
    top = (height - detail.shape[0]) // 2
    canvas[top:top + detail.shape[0], width + 6:] = detail
    return canvas


def _jpeg(image):
    ok, jpeg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise OSError('Could not encode rider evidence.')
    return jpeg.tobytes()


def encoded_views(pair, head):
    measured = [(pair, head), *head.get('other_views', ())]
    if 'preferred_view' in head:
        measured.insert(0, head['preferred_view'])
    for sample, observation in measured[:MAX_RIDER_PHOTOS]:
        yield RiderPhoto(sample.timestamp, bool(observation.get('blur_warning')), _jpeg(rider_image(sample, observation)))
    remaining = max(0, MAX_RIDER_PHOTOS - len(measured))
    for timestamp, image in head.get('nearby_views', ())[:remaining]:
        yield RiderPhoto(timestamp, False, _jpeg(image), context_only=True)


def write_review_photos(folder, stem, pair, head):
    photos = []
    for slot, view in enumerate(encoded_views(pair, head), 1):
        filename = f'{stem}.jpg' if slot == 1 else f'{stem}-view-{slot}.jpg'
        (folder / filename).write_bytes(view.jpeg)
        photos.append(dict(image=filename, evidence_seconds=round(view.timestamp, 3),
                           blur_warning=view.blur_warning, context_only=view.context_only))
    if 'preferred_view' in head:
        photos[0]['selected_for_clarity'] = True
        photos[1]['original_detection'] = True
    return photos
