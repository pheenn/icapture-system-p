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

sys.path.append(str(Path(__file__).parent.parent))

from config import OCR_CONFIG, PLATE_DETECTION_CONFIG, STORAGE_CONFIG
from modules import evidence_manager
from utils.logger import get_logger
from utils.image_processing import preprocess_for_ocr, save_image

logger = get_logger('plate_recognition')

class PlateRecognizer:
    """License plate detection and OCR for Philippine plates"""
    
    def __init__(self, tesseract_cmd=None, min_confidence=0.5):
        """
        Initialize plate recognizer
        
        Args:
            tesseract_cmd: Path to tesseract executable
            min_confidence: Minimum OCR confidence (0-1)
        """
        # Set Tesseract path
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        elif OCR_CONFIG['tesseract_cmd']:
            pytesseract.pytesseract.tesseract_cmd = OCR_CONFIG['tesseract_cmd']
        
        self.min_confidence = min_confidence or OCR_CONFIG['min_confidence']
        self.ocr_config = OCR_CONFIG['config']
        self.plate_pattern = re.compile(OCR_CONFIG['philippine_plate_pattern'])
        self.storage_dir = STORAGE_CONFIG['plate_dir']
        self.plate_model = None
        self.plate_model_error = None

        if PLATE_DETECTION_CONFIG.get('enabled', True):
            try:
                from ultralytics import YOLO
                model_path = Path(PLATE_DETECTION_CONFIG['model_path'])
                if not model_path.is_file():
                    raise FileNotFoundError(f"Plate model not found: {model_path}")
                self.plate_model = YOLO(str(model_path))
                logger.info(
                    "Plate YOLO loaded: %s (classes=%s, conf=%.2f)",
                    model_path,
                    self.plate_model.names,
                    PLATE_DETECTION_CONFIG['confidence_threshold'])
            except Exception as exc:
                self.plate_model_error = str(exc)
                logger.exception(
                    "Plate YOLO unavailable; OpenCV fallback will be used: %s", exc)
        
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
        """
        Preprocess plate image for OCR
        
        Args:
            plate_img: numpy array (BGR)
        
        Returns:
            Preprocessed image
        """
        return preprocess_for_ocr(plate_img)
    
    def recognize_text(self, plate_img):
        """
        Extract text from plate image using Tesseract OCR
        
        Args:
            plate_img: numpy array (BGR or grayscale)
        
        Returns:
            dict: {
                'text': str,
                'confidence': float,
                'raw_text': str
            }
        """
        try:
            # Preprocess
            processed = self.preprocess_plate_image(plate_img)
            
            # Get OCR data with confidence
            ocr_data = pytesseract.image_to_data(
                processed,
                config=self.ocr_config,
                output_type=pytesseract.Output.DICT
            )
            
            # Extract text and confidence
            texts = []
            confidences = []
            
            for i, text in enumerate(ocr_data['text']):
                if text.strip():  # Ignore empty strings
                    texts.append(text)
                    conf = int(ocr_data['conf'][i])
                    if conf > 0:
                        confidences.append(conf)
            
            # Combine text
            raw_text = ' '.join(texts)
            avg_confidence = sum(confidences) / len(confidences) if confidences else 0.0
            
            # Clean and format text
            cleaned_text = self.clean_plate_text(raw_text)
            
            return {
                'text': cleaned_text,
                'confidence': avg_confidence / 100.0,  # Normalize to 0-1
                'raw_text': raw_text
            }
        except Exception as e:
            logger.error(f"OCR error: {e}")
            return {
                'text': '',
                'confidence': 0.0,
                'raw_text': ''
            }
    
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
    
    def recognize_plate(self, frame, violation_code=None, save_image_file=True):
        """
        Complete plate recognition workflow
        
        Args:
            frame: Input frame (from plate camera)
            violation_code: Optional violation code for saving
            save_image_file: Whether to save plate image
        
        Returns:
            dict: {
                'plate_number': str or None,
                'confidence': float,
                'is_valid': bool,
                'plate_image_path': str or None,
                'regions_found': int
            }
        """
        try:
            # Detect plate regions
            plate_regions = self._detect_plate_candidates(frame)
            
            if not plate_regions:
                logger.warning("No plate regions detected")
                return {
                    'plate_number': None,
                    'confidence': 0.0,
                    'is_valid': False,
                    'plate_image_path': None,
                    'regions_found': 0,
                    'plate_detection_confidence': 0.0,
                    'detection_source': None
                }
            
            # Try OCR on each detected region
            best_result = None
            best_confidence = 0.0
            best_plate_img = None
            best_detection_confidence = 0.0
            best_detection_source = None
            best_evidence_img = None
            best_evidence_score = -1.0
            best_evidence_detection_confidence = 0.0
            best_evidence_source = None
            
            for x, y, w, h, detection_confidence, detection_source in plate_regions:
                # Crop plate region
                plate_img = frame[y:y+h, x:x+w]
                
                # Run OCR
                result = self.recognize_text(plate_img)

                # Plate evidence is useful even when OCR cannot confidently
                # read the characters. Prefer detector confidence, then image
                # sharpness, so the violation stores the clearest plate-camera
                # crop instead of a full frame or an unrelated region.
                gray_plate = cv2.cvtColor(plate_img, cv2.COLOR_BGR2GRAY)
                sharpness = cv2.Laplacian(gray_plate, cv2.CV_64F).var()
                evidence_score = float(detection_confidence) + min(
                    float(sharpness) / 100000.0, 0.05)
                if evidence_score > best_evidence_score:
                    best_evidence_score = evidence_score
                    best_evidence_img = plate_img.copy()
                    best_evidence_detection_confidence = detection_confidence
                    best_evidence_source = detection_source
                
                # Check if valid and better than previous
                is_valid = self.validate_philippine_format(result['text'])
                
                if is_valid and result['confidence'] > best_confidence:
                    best_confidence = result['confidence']
                    best_result = result
                    best_plate_img = plate_img
                    best_detection_confidence = detection_confidence
                    best_detection_source = detection_source
            
            # Always save the best detected plate crop for evidence. OCR
            # validity controls only plate_number, not whether the plate image
            # is preserved.
            plate_image_path = None
            evidence_img = best_plate_img if best_plate_img is not None else best_evidence_img
            if evidence_img is not None and save_image_file and violation_code:
                plate_image_path = self.save_plate_image(evidence_img, violation_code)
            
            if best_result:
                logger.info(f"Plate recognized: {best_result['text']} (conf: {best_result['confidence']:.3f})")
                return {
                    'plate_number': best_result['text'],
                    'confidence': best_result['confidence'],
                    'is_valid': True,
                    'plate_image_path': plate_image_path,
                    'regions_found': len(plate_regions),
                    'plate_detection_confidence': best_detection_confidence,
                    'detection_source': best_detection_source,
                    'plate_crop': evidence_img,
                }
            else:
                logger.warning("No valid plate number recognized")
                return {
                    'plate_number': None,
                    'confidence': 0.0,
                    'is_valid': False,
                    'plate_image_path': plate_image_path,
                    'regions_found': len(plate_regions),
                    'plate_detection_confidence': best_evidence_detection_confidence,
                    'detection_source': best_evidence_source,
                    'plate_crop': best_evidence_img,
                }
        except Exception as e:
            logger.error(f"Plate recognition error: {e}")
            return {
                'plate_number': None,
                'confidence': 0.0,
                'is_valid': False,
                'plate_image_path': None,
                'regions_found': 0,
                'plate_detection_confidence': 0.0,
                'detection_source': None
            }

    def recognize_best_frame(self, frames, violation_code=None, save_image_file=True):
        """OCR only the sharpest recent frames and keep the strongest result."""
        best = None
        best_score = -1.0
        usable = [frame for frame in frames if frame is not None]
        if usable:
            # The history is newest-first. Always include the newest frame,
            # then add the three sharpest alternatives from the event window.
            ranked = sorted(
                usable[1:],
                key=lambda frame: cv2.Laplacian(
                    cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.CV_64F
                ).var(),
                reverse=True)
            candidates = [usable[0]] + ranked[:3]
        else:
            candidates = []
        for frame in candidates:
            result = self.recognize_plate(frame, save_image_file=False)
            score = result.get('confidence', 0.0)
            if result.get('is_valid'):
                score += 1.0
            elif result.get('regions_found', 0):
                # If OCR fails, still select the frame whose plate detector is
                # most confident. This is the crop shown as plate evidence.
                score += 0.1 + result.get('plate_detection_confidence', 0.0)
            if score > best_score:
                best, best_score = result, score
                best['source_frame'] = frame
            if result.get('is_valid') and result.get('confidence', 0) >= self.min_confidence:
                break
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

def get_recognizer():
    """Get or create plate recognizer singleton"""
    global _recognizer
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
