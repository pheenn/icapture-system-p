"""
License Plate Recognition Module for iCapture System
OCR system optimized for Philippine license plates
"""

import cv2
import numpy as np
import pytesseract
import re
import sys
from pathlib import Path
from datetime import datetime
import os
import threading

sys.path.append(str(Path(__file__).parent.parent))

from config import BASE_DIR, OCR_CONFIG, PLATE_DETECTION_CONFIG, STORAGE_CONFIG
from modules import evidence_manager
from utils.logger import get_logger
from utils.image_processing import crop_with_margin, preprocess_for_ocr, save_image

logger = get_logger('plate_recognition')


def probe_tesseract(command):
    """Run one English text line at startup, never from the health polling loop."""
    pytesseract.pytesseract.tesseract_cmd = str(command)
    if Path(command) == BASE_DIR / 'local/ocr/Library/bin/tesseract.exe':
        os.environ.setdefault('TESSDATA_PREFIX', str(BASE_DIR / 'local/ocr/share/tessdata'))
    sample = np.full((95, 360), 255, np.uint8)
    cv2.putText(sample, '123ABC', (20, 68), cv2.FONT_HERSHEY_SIMPLEX, 2, 0, 3, cv2.LINE_AA)
    try:
        text = pytesseract.image_to_string(sample, lang='eng', config='--psm 7', timeout=8)
        return ''.join(text.split()) == '123ABC'
    except (OSError, RuntimeError, pytesseract.TesseractNotFoundError) as exc:
        logger.warning('Tesseract English OCR unavailable: %s', exc)
        return False


def motorcycle_views(pair, head):
    """Keep only measured views of this bike, detached from the full frames."""
    if head.get('plate_ambiguous'):
        return []
    views = []
    for sample, observation in [(pair, head), *head.get('other_views', ())][:3]:
        bike = observation.get('motorcycle_match', {}).get('matched_motorcycle', {})
        if observation.get('plate_ambiguous') or bike.get('bbox') is None:
            continue
        bounds = tuple(int(n) for n in bike['bbox'])
        crop = crop_with_margin(sample.wide_frame, bounds, .04)
        if crop.size:
            views.append(crop.copy())
    return views


class PlateRecognizer:
    """License plate detection and OCR for Philippine plates"""
    
    def __init__(self, tesseract_cmd=None, min_confidence=None, *, model_path=None):
        """
        Initialize plate recognizer
        
        Args:
            tesseract_cmd: Path to tesseract executable
            min_confidence: Minimum OCR confidence (0-1)
        """
        self.ocr_ready = probe_tesseract(tesseract_cmd or OCR_CONFIG['tesseract_cmd'])
        self.min_confidence = OCR_CONFIG['min_confidence'] if min_confidence is None else min_confidence
        self._predict_lock = threading.Lock()
        self.ocr_config = OCR_CONFIG['config']
        self.plate_pattern = re.compile(OCR_CONFIG['philippine_plate_pattern'])
        self.storage_dir = STORAGE_CONFIG['plate_dir']
        self.plate_model = None
        self.plate_model_error = None

        if model_path is not None or PLATE_DETECTION_CONFIG['enabled']:
            try:
                from ultralytics import YOLO
                model_path = Path(model_path or PLATE_DETECTION_CONFIG['model_path'])
                if not model_path.is_file():
                    raise FileNotFoundError(f"Plate model not found: {model_path}")
                model = YOLO(str(model_path))
                labels = [re.sub('[^a-z]', '', str(v).lower()) for v in model.names.values()]
                if model.task != 'detect' or len(labels) != 1 or labels[0] not in (
                        'licenseplate', 'licenceplate', 'numberplate', 'plate', 'motorcyclelicenseplate'):
                    raise ValueError('Expected a single-class license plate detector')
                self.plate_model = model
                logger.info(
                    "Plate YOLO loaded: %s (classes=%s, conf=%.2f)",
                    model_path,
                    self.plate_model.names,
                    PLATE_DETECTION_CONFIG['confidence_threshold'])
            except Exception as exc:
                self.plate_model_error = str(exc)
                logger.exception(
                    "Plate YOLO unavailable: %s", exc)
        
        # Ensure storage directory exists
        os.makedirs(self.storage_dir, exist_ok=True)
        
        logger.info("PlateRecognizer initialized")
    
    def _detect_plate_regions_opencv(self, frame):
        """
        Detect license plate region in frame
        Uses edge detection and contour analysis
        
        Args:
            frame: numpy array (BGR)
        
        Returns:
            list: Detected plate regions [(x, y, w, h), ...]
        """
        try:
            # Convert to grayscale
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            
            # Bilateral filter to reduce noise while keeping edges
            filtered = cv2.bilateralFilter(gray, 11, 17, 17)
            
            # Edge detection
            edged = cv2.Canny(filtered, 30, 200)
            
            # Find contours
            contours, _ = cv2.findContours(edged.copy(), cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
            
            # Sort contours by area (largest first)
            contours = sorted(contours, key=cv2.contourArea, reverse=True)[:10]
            
            plate_regions = []
            
            for contour in contours:
                # Approximate contour
                peri = cv2.arcLength(contour, True)
                approx = cv2.approxPolyDP(contour, 0.018 * peri, True)
                
                # Look for rectangular contours (4 points)
                if len(approx) == 4:
                    x, y, w, h = cv2.boundingRect(approx)
                    
                    # Check aspect ratio (Philippine plates ~3:1 to 4:1)
                    aspect_ratio = w / float(h) if h > 0 else 0
                    
                    # Check minimum size
                    if aspect_ratio > 2.0 and aspect_ratio < 5.0 and w > 80 and h > 20:
                        plate_regions.append((x, y, w, h))
            
            return [(x, y, w, h, 0.0, 'opencv') for x, y, w, h in plate_regions]
        except Exception as e:
            logger.error(f"OpenCV plate detection error: {e}")
            return []

    def _detect_plate_candidates(self, frame):
        """Return plate candidates as (x, y, w, h, confidence, source)."""
        candidates = []
        if self.plate_model is not None:
            try:
                # Live processing and footage tests share the Ultralytics predictor.
                with self._predict_lock:
                    results = self.plate_model.predict(
                        source=frame,
                        conf=PLATE_DETECTION_CONFIG['confidence_threshold'],
                        imgsz=PLATE_DETECTION_CONFIG['image_size'],
                        verbose=False)
                frame_h, frame_w = frame.shape[:2]
                padding_ratio = PLATE_DETECTION_CONFIG.get('crop_padding_ratio', 0.05)
                for result in results:
                    if result.boxes is None:
                        continue
                    for box in result.boxes:
                        x1, y1, x2, y2 = box.xyxy[0].tolist()
                        confidence = float(box.conf[0])
                        box_w, box_h = x2 - x1, y2 - y1
                        pad_x = box_w * padding_ratio
                        pad_y = box_h * padding_ratio
                        x1 = max(0, int(x1 - pad_x))
                        y1 = max(0, int(y1 - pad_y))
                        x2 = min(frame_w, int(x2 + pad_x))
                        y2 = min(frame_h, int(y2 + pad_y))
                        if x2 > x1 and y2 > y1:
                            candidates.append(
                                (x1, y1, x2 - x1, y2 - y1, confidence, 'yolo'))
                if candidates:
                    candidates.sort(key=lambda item: item[4], reverse=True)
                    logger.info(
                        "Plate YOLO found %d candidate(s); best confidence %.3f",
                        len(candidates), candidates[0][4])
                    return candidates
                logger.info("Plate YOLO found no candidates")
            except Exception as exc:
                logger.exception("Plate YOLO inference failed: %s", exc)

        if PLATE_DETECTION_CONFIG.get('opencv_fallback', True):
            fallback = self._detect_plate_regions_opencv(frame)
            if fallback:
                logger.info("OpenCV plate fallback found %d candidate(s)", len(fallback))
            return fallback
        return []

    def detect_plate_region(self, frame):
        """Backward-compatible region API returning (x, y, w, h) tuples."""
        return [candidate[:4] for candidate in self._detect_plate_candidates(frame)]
    
    def preprocess_plate_image(self, plate_img):
        """Exclude the frame, screws and small legends from single-line OCR."""
        gray = cv2.cvtColor(plate_img, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
        stats = cv2.connectedComponentsWithStats(mask)[2][1:]
        chars = [(x, y, width, height) for x, y, width, height, area in stats
                 if .28*h < height < .94*h and .008*w < width < .32*w and area >= .06*width*height]
        if 5 <= len(chars) <= 8:
            left = min(x for x, _, _, _ in chars)
            top = min(y for _, y, _, _ in chars)
            right = max(x+width for x, _, width, _ in chars)
            bottom = max(y+height for _, y, _, height in chars)
            # Use only a dominant, aligned line. Widen condensed fonts for Tesseract.
            if right-left >= .55*w and min(c[3] for c in chars) >= .7*(bottom-top):
                scale = 72 / (bottom-top)
                stretch = 1.6 if (right-left) / (bottom-top) < 3.6 else 1
                line = cv2.resize(gray[top:bottom, left:right],
                                  (round((right-left)*scale*stretch), 72),
                                  interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
                return cv2.copyMakeBorder(line, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)
        return preprocess_for_ocr(plate_img)

    @staticmethod
    def _aligned_line(plate_img):
        """Deskew a six-character row using the glyphs, ignoring the bracket and lamp."""
        gray = cv2.cvtColor(plate_img, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        if w < 48 or h < 15:
            return None
        light = float(np.percentile(gray, 90))
        mask = cv2.threshold(gray, .78 * light, 255, cv2.THRESH_BINARY_INV)[1]
        stats = cv2.connectedComponentsWithStats(mask)[2][1:]
        chars = sorted((x, y, cw, ch) for x, y, cw, ch, area in stats
                       if .16*h <= ch < .75*h and .02*w < cw < .23*w
                       and x > 0 and y > 0 and x+cw < w and y+ch < h and area >= .06*cw*ch)
        if not 6 <= len(chars) <= 9:
            return None
        height = float(np.median([c[3] for c in chars]))
        # Discard small fasteners. Reject a row with extra character-sized marks.
        chars = [c for c in chars if .75*height <= c[3] <= 1.25*height]
        if len(chars) != 6 or height < 9:
            return None
        centers = np.float32([(x+cw/2, y+ch/2) for x, y, cw, ch in chars])
        gaps = np.diff(centers[:, 0])
        if min(gaps) < .22*height or max(gaps) > 1.8*height or np.ptp(centers[:, 0]) < .42*w:
            return None
        slope, offset = np.polyfit(centers[:, 0], centers[:, 1], 1)
        residual = centers[:, 1] - slope*centers[:, 0] - offset
        if abs(slope) > .5 or max(abs(residual)) > .2*height:
            return None
        center = centers.mean(axis=0)
        glyph_width = float(np.median([c[2] for c in chars]))
        span = float(np.ptp(centers[:, 0])) * np.hypot(1, slope) + glyph_width * 1.3
        stretch = 1.6 if glyph_width < .65 * height else 1.
        # Normalize character height to 48 px plus a small vertical margin.
        width = round(span * 48 / height * stretch)
        angle = np.degrees(np.arctan(slope))
        transform = cv2.getRotationMatrix2D(tuple(map(float, center)), angle, 48 / height)
        transform[:, 2] += np.array([width/(2*stretch), 30]) - center
        transform[0] *= stretch
        line = cv2.warpAffine(gray, transform, (width, 60), flags=cv2.INTER_CUBIC, borderValue=255)
        return cv2.copyMakeBorder(line, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)

    def _read_line(self, image, config):
        data = pytesseract.image_to_data(image, config=config, output_type=pytesseract.Output.DICT,
                                         lang='eng', timeout=4)
        words = [(text.strip(), float(conf)) for text, conf in zip(data['text'], data['conf']) if text.strip()]
        raw = ' '.join(word for word, _ in words)
        confidence = max(0., min((conf for _, conf in words), default=0)) / 100
        return dict(text=self.clean_plate_text(raw), confidence=confidence, raw_text=raw)

    def recognize_text(self, plate_img):
        """Try the aligned row, retaining the original path for other layouts."""
        empty = dict(text='', confidence=0., raw_text='')
        if not self.ocr_ready:
            return empty
        try:
            aligned = self._aligned_line(plate_img)
            if aligned is not None:
                # Preserve word breaks to measure both groups independently.
                # A whitelist can concatenate two good words with zero confidence.
                reading = self._read_line(aligned, '--psm 7 --oem 3')
                if (reading['confidence'] >= self.min_confidence and
                        re.fullmatch(r'[0-9]{3}[ -]?[A-Z]{3}', reading['raw_text'])):
                    return reading
            return self._read_line(self.preprocess_plate_image(plate_img), self.ocr_config)
        except Exception as exc:
            logger.error('OCR error: %s', exc)
            return empty

    def clean_plate_text(self, text):
        """
        Clean and format OCR text to match Philippine plate format
        
        Args:
            text: Raw OCR text
        
        Returns:
            Cleaned plate number
        """
        # The target motorcycle layout is 529VXI: three digits followed by
        # three letters, without a separator.
        normalized = re.sub(r'[^A-Z0-9]', '', str(text or '').upper())
        if len(normalized) != 6:
            return normalized

        digit_corrections = {
            'O': '0', 'Q': '0', 'D': '0',
            'I': '1', 'L': '1',
            'Z': '2', 'S': '5', 'B': '8',
        }
        letter_corrections = {
            '0': 'O', '1': 'I', '2': 'Z',
            '5': 'S', '8': 'B',
        }
        number_part = ''.join(
            digit_corrections.get(char, char) for char in normalized[:3])
        letter_part = ''.join(
            letter_corrections.get(char, char) for char in normalized[3:])
        return number_part + letter_part
    
    def validate_philippine_format(self, plate_text):
        """
        Validate if text matches Philippine plate format
        
        Args:
            plate_text: Plate number string
        
        Returns:
            bool: True if valid format
        """
        normalized = re.sub(r'[^A-Z0-9]', '', str(plate_text or '').upper())
        return bool(self.plate_pattern.fullmatch(normalized))
    
    def save_plate_image(self, plate_img, violation_code):
        """
        Save plate image to disk
        
        Args:
            plate_img: numpy array
            violation_code: Violation identifier
        
        Returns:
            str: Web-accessible URL path or None
        """
        # A rejected attachment may discard only its own freshly generated crop.
        from uuid import uuid4
        violation_code = f"{violation_code}_{uuid4().hex}"
        try:
            result = evidence_manager.save_evidence_image(
                image=plate_img,
                violation_code=violation_code,
                image_type='plate',
            )
            logger.info(
                'Managed plate evidence saved: %s (%d bytes)',
                result['relative_path'], result['file_size'])
            return result['relative_path']
        except Exception as e:
            logger.warning('Managed plate save failed, using legacy path: %s', e)
            try:
                filename = f"{violation_code}_plate.{STORAGE_CONFIG['image_format']}"
                filepath = os.path.join(self.storage_dir, filename)
                success = save_image(
                    plate_img, filepath, quality=STORAGE_CONFIG['jpeg_quality'])
                return (f"/api/images/violations/plates/{filename}"
                        if success else None)
            except Exception as fallback_error:
                logger.error('Plate evidence save error: %s', fallback_error)
                return None

    def save_plate_candidate(self, frame, violation_code):
        """Save only a detected plate-shaped crop, never an unrelated full frame."""
        regions = self._detect_plate_candidates(frame)
        if not regions:
            logger.info('Plate evidence skipped: no plate-shaped region found')
            return None
        x, y, w, h, _, _ = max(regions, key=lambda region: region[2] * region[3])
        return self.save_plate_image(frame[y:y + h, x:x + w], violation_code)

    def has_plate_candidate(self, frame):
        """Return whether the trained detector sees a plate in this frame."""
        if frame is None:
            return False
        return bool(self._detect_plate_candidates(frame))

    @staticmethod
    def select_full_frame_evidence(frames):
        """Pick the frame with the strongest scene change from an event window.

        Plate history is newest-first. A passing motorcycle normally creates a
        larger inter-frame change than the empty road, making this a safer
        full-frame fallback than always saving the newest (often empty) frame.
        """
        usable = [frame for frame in frames if frame is not None]
        if not usable:
            return None
        if len(usable) == 1:
            return usable[0]

        previews = [
            cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (320, 180))
            for frame in usable
        ]
        best_index = 0
        best_change = -1.0
        for index, preview in enumerate(previews):
            change = 0.0
            if index > 0:
                change += float(cv2.absdiff(
                    preview, previews[index - 1]).mean())
            if index + 1 < len(previews):
                change += float(cv2.absdiff(
                    preview, previews[index + 1]).mean())
            if change > best_change:
                best_change = change
                best_index = index
        return usable[best_index]
    
    def recognize_plate(self, frame, violation_code=None, save_image_file=True, *, candidates=None):
        """Return a single evidence crop even when the text needs manual review."""
        empty = dict(plate_number=None, confidence=0.0, is_valid=False,
                     plate_image_path=None, regions_found=0, plate_detection_confidence=0.0,
                     detection_source=None)
        try:
            if candidates is None:
                candidates = self._detect_plate_candidates(frame)
            if len(candidates) != 1:
                return dict(empty, regions_found=len(candidates))
            x, y, w, h, confidence, source = candidates[0]
            crop = frame[y:y+h, x:x+w].copy()
            evidence = dict(empty, regions_found=1, plate_crop=crop,
                            plate_detection_confidence=confidence, detection_source=source)
            if save_image_file and violation_code:
                evidence['plate_image_path'] = self.save_plate_image(crop, violation_code)
        except Exception:
            logger.exception('Plate detection failed')
            return empty
        try:
            reading = self.recognize_text(crop)
            # Do not silently turn a different layout into a supported one by
            # guessing visually similar digits and letters.
            if (reading['confidence'] >= self.min_confidence and reading['confidence'] > 0
                    and self.validate_philippine_format(reading.get('raw_text', reading['text']))
                    and self.validate_philippine_format(reading['text'])):
                evidence.update(plate_number=reading['text'], confidence=reading['confidence'],
                                is_valid=True)
        except Exception:
            logger.exception('Plate OCR failed, keeping crop for review')
        return evidence

    def recognize_best_frame(self, frames, violation_code=None, save_image_file=True):
        """Prioritize the actual plate, even if the road behind it is blurry."""
        best = None
        best_score = -1.0
        usable = [frame for frame in frames if frame is not None]
        if len(usable) > 4:
            # Find the plates first, then spend at most four OCR attempts on
            # the largest confident crops. Reuse each detection for OCR.
            ranked = []
            for frame in usable:
                regions = self._detect_plate_candidates(frame)
                if len(regions) > 1:
                    return dict(regions_found=len(regions), is_valid=False,
                                plate_number=None, confidence=0., plate_image_path=None)
                if regions:
                    _, _, w, h, confidence, _ = regions[0]
                    ranked.append((confidence * (w*h)**.5, frame, regions))
            ranked.sort(key=lambda entry: entry[0], reverse=True)
            candidates = [(frame, regions) for _, frame, regions in ranked[:4]]
        else:
            candidates = [(frame, None) for frame in usable]
        readings = set()
        for frame, regions in candidates:
            result = self.recognize_plate(frame, save_image_file=False, candidates=regions)
            if result.get('regions_found', 0) > 1:
                return result
            score = result.get('confidence', 0.0)
            if result.get('is_valid'):
                readings.add(result['plate_number'])
                score += 1.0
            elif result.get('regions_found', 0):
                # If OCR fails, still select the frame whose plate detector is
                # most confident. This is the crop shown as plate evidence.
                score += 0.1 + result.get('plate_detection_confidence', 0.0)
            if score > best_score:
                best, best_score = result, score
                best['source_frame'] = frame
        if len(readings) > 1:
            best.update(is_valid=False, plate_number=None, confidence=0.0)
        if best is None:
            return {'plate_number': None, 'confidence': 0.0, 'is_valid': False,
                    'plate_image_path': None, 'regions_found': 0,
                    'plate_detection_confidence': 0.0,
                    'detection_source': None,
                    'source_frame': usable[0] if usable else None}
        if save_image_file and violation_code and best.get('plate_crop') is not None:
            best['plate_image_path'] = self.save_plate_image(
                best['plate_crop'], violation_code)
        elif (save_image_file and violation_code and
              PLATE_DETECTION_CONFIG.get('save_full_frame_fallback', True)):
            full_frame = self.select_full_frame_evidence(usable)
            if full_frame is not None:
                best['plate_image_path'] = self.save_plate_image(
                    full_frame, violation_code)
                best['detection_source'] = 'full_frame_motion_fallback'
                best['source_frame'] = full_frame
                logger.info(
                    'No plate crop found; saved motion-selected full plate '
                    'camera frame as evidence')
        logger.info('Plate event window checked %s optimized frame(s)', len(candidates))
        return best

# Singleton instance
_recognizer = None
_init_lock = threading.Lock()

def get_recognizer():
    """Get or create plate recognizer singleton"""
    global _recognizer
    with _init_lock:
        if _recognizer is None:
            _recognizer = PlateRecognizer()
    return _recognizer

if __name__ == '__main__':
    # Test plate recognition
    print("Testing Plate Recognition Module...")
    recognizer = PlateRecognizer()
    
    # Test with webcam
    cap = cv2.VideoCapture(0)
    
    if cap.isOpened():
        print("Press 'q' to quit, SPACE to capture")
        
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            
            # Show frame
            cv2.imshow('Plate Recognition (Press SPACE)', frame)
            
            key = cv2.waitKey(1) & 0xFF
            if key == ord('q'):
                break
            elif key == ord(' '):  # Space bar
                print("\nProcessing...")
                result = recognizer.recognize_plate(frame, save_image_file=False)
                print(f"Plate: {result['plate_number']}")
                print(f"Confidence: {result['confidence']:.3f}")
                print(f"Valid: {result['is_valid']}")
        
        cap.release()
        cv2.destroyAllWindows()
    else:
        print("Failed to open camera")
