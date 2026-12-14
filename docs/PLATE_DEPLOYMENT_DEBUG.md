# Plate detector deployment and debugging

The deployed plate pipeline is:

`plate-camera frame -> YOLO11s plate crop -> Tesseract OCR -> format validation`

If YOLO cannot load, fails during inference, or detects no plate, the OpenCV
contour detector remains available as a fallback.

## Expected startup evidence

Activate the deployment environment before starting the backend:

```powershell
conda activate icapture
```

The log should contain:

```text
Plate YOLO loaded: ...best.pt (classes={0: 'license_plate'}, conf=0.25)
```

If the backend is started from another Python environment, `ultralytics` may
be missing even though it is installed in `icapture`.

## Fast checks

Verify the checkpoint:

```powershell
python -c "from ultralytics import YOLO; m=YOLO(r'backend\models\plate\best.pt'); print(m.names, m.model.yaml.get('nc'), m.model.yaml.get('yaml_file'))"
```

Expected: `{0: 'license_plate'}`, `1`, and `yolo11s.yaml`.

Verify Tesseract:

```powershell
tesseract --version
```

Watch the newest backend log for these messages:

- `Plate YOLO found ...`: model inference works.
- `Plate YOLO found no candidates`: camera/domain or confidence problem.
- `OpenCV plate fallback found ...`: fallback was used.
- `No valid plate number recognized`: detection worked, OCR/format failed.
- `OCR error`: Tesseract installation/configuration problem.

## Symptom map

| Symptom | Likely cause | First action |
|---|---|---|
| YOLO unavailable at startup | Wrong environment, missing package/model | Activate `icapture`; verify model path |
| No YOLO candidates | Threshold, camera angle, distance, darkness, domain shift | Lower `PLATE_DETECTION_CONFIDENCE` to `0.15` temporarily |
| False plate boxes | Threshold too low or weak negative-data coverage | Raise threshold to `0.40`; collect false positives |
| Plate box clips characters | Crop too tight | Raise `PLATE_CROP_PADDING_RATIO` from `0.05` to `0.10` |
| Plate detected but number is empty | OCR/preprocessing or Tesseract problem | Inspect saved crop; run `tesseract --version` |
| OCR text looks right but is rejected | Regex does not support that plate format | Review `philippine_plate_pattern` in `config.py` |
| Correct plate, low OCR confidence | Tesseract confidence is not calibrated | Judge exact-match results, not confidence alone |
| Live feed becomes slow/frozen | CPU inference latency or queued events | Check inference timing; use GPU or a smaller/exported model |
| Wrong vehicle plate paired to rider | Camera pairing/synchronization issue | Check pair ID, direction, timestamps, frame history |
| No plate image saved | No valid OCR result or no candidate crop | Search logs for detection source and OCR result |

## Runtime tuning without code edits

Set these in the project `.env`, then restart the backend:

```dotenv
PLATE_DETECTION_ENABLED=true
PLATE_DETECTION_CONFIDENCE=0.25
PLATE_DETECTION_IMAGE_SIZE=640
PLATE_CROP_PADDING_RATIO=0.05
PLATE_OPENCV_FALLBACK=true
```

Rollback is immediate: set `PLATE_DETECTION_ENABLED=false` and restart. The
system will use the existing OpenCV detector while the model issue is checked.

## Values that must remain separate

- `detection_confidence`: helmet-violation detector confidence.
- `plate_detection_confidence`: YOLO license-plate detector confidence.
- `ocr_confidence`: Tesseract text confidence.

Do not average them into one score while debugging; each identifies a
different stage of the pipeline.
