# Helmet detection and field checks

Follow [the run guide](../HOW_TO_RUN.md) to install dependencies. This document explains what the system checks, how to interpret a replay and what still requires camera testing.

## Select trusted weights

The helmet model must be an Ultralytics-compatible object detector with named head or helmet boxes. It must include both a helmet class (`helmet`, `with_helmet`) and a bare-head class (`no_helmet`, `no-helmet`). The loader normalizes spaces and case. A classifier, full-body rider detector, numeric labels or a generic COCO model cannot substitute for a head detector. An incompatible selected file disables detection. Use only trusted checkpoints, especially when loading PyTorch files.

The app selects a helmet checkpoint in this order.

1. A nonempty `HELMET_MODEL_PATH`. Use an absolute path.
2. `backend/models/yolov5/best.pt`, the project's custom checkpoint, if present.
3. `backend/models/helmet/helmet.onnx`, the optional public detector installed below.

Restart after changing the model. Inspect the startup log for the filename and class mapping. Custom checkpoints trained with the original YOLOv5 repository may need export with their training environment to an Ultralytics-compatible detection format. Keep a separate copy of the original. The ONNX loader uses 640 × 640 CPU inference. The motorcycle model must have the COCO motorcycle label at class 3.

### Public model option

`python backend/setup_models.py` installs all three detectors and checks Tesseract. It checks SHA-256 digests and preserves different installed weights. For just the two detectors below, use `--without-plate`. For an offline installation of these two models, copy the **original** files to a folder and pass `--without-plate --from-dir path/to/folder`. See [plate setup](PLATE_DEPLOYMENT_DEBUG.md) for the third model and OCR packages. Review upstream terms for your intended use and distribution.

| Original file | Source and terms | Pinned SHA-256 |
| --- | --- | --- |
| `helmet.onnx` | [Smolry/Helmet-classifer, YOLO11s](https://huggingface.co/Smolry/Helmet-classifer/tree/91e498a0a6bf2972ec52c36fc5ed0724341bc461), AGPL-3.0 per model card. The author credits [this Roboflow dataset](https://app.roboflow.com/smolry/helmet-detection_yolov8-8jenr/1/images). | `d7f1c2a38c341d55dae7478f3ba19a27ac2b3a6d4006cd843eebebbc5508888a` |
| `yolov5su.pt` | [Ultralytics v8.3.0 asset](https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov5su.pt), [Ultralytics licensing](https://www.ultralytics.com/license) | `054272ddbbb3035cea7ff6b97e5becea63d2cc57a4f06a2a8133f4d1a56e74ed` |

The pinned ONNX file expects a batch of eight. The installer changes the batch dimension and matching reshape constants to one, validates the graph and saves a separate local copy. The hash above applies to the download. A comparison on one annotated validation tile produced identical raw outputs for its original batch entry and the converted graph. This checks conversion on one input only.

## Interpret a candidate

- The default local detector requires positive `no_helmet` evidence at confidence 0.50 or higher. Confidence scores are model outputs. They do not measure the probability that a person committed an offense.
- A head must be large enough to review, plausibly positioned over a motorcycle and distinguishable from other candidate bikes. Overlapping, contradictory head labels are excluded. Riders and passengers have separate tracks.
- The default motorcycle check requires at least three observations over at least 0.75 seconds, travel of 0.60 median motorcycle widths, consistent direction and recent movement. The tracker uses acquisition times. A stationary motorcycle is intentionally excluded.
- The live preview uses repeated head observations for a confirmed label. Manual review also accepts a single measured potential violation on a short pass. A single view has unknown motion and can go to review when the virtual line is disabled. Overlapping bikes with an ambiguous head match do not supply evidence.
- A visible face inside an open helmet can cause a brief switch to “No helmet.” For the same rider on the same motorcycle, the system keeps this reading at “Checking” and excludes it from alert photos when there are at least three previous helmet readings at confidence 0.50 or higher, at least twice as many as bare-head readings including the current one, and the latest helmet reading is within 1.5 seconds. This check covers the first half second of each uninterrupted run of bare-head readings. A helmet reading at confidence 0.50 or higher resets that timer. The overall counts stay with the rider. A persistent change can still go to manual review. A passenger has a separate history.
- The system ranks measured head crops by sharpness, brightness, contrast, size and detection confidence. It keeps up to three measured frames of the same rider and motorcycle. Each saved photo pairs a clean motorcycle view with a close-up of the rider’s head. The officer selects the photo to approve. The pass closes after the rider track times out or the recording ends. A lost track or a change in camera angle can still cause misses or duplicates.
- Live cameras, uploaded tests and offline replays search available source frames within 0.25 seconds of each potential violation. Each main stream keeps a rolling buffer limited to 0.6 seconds, 20 frames and 80 MiB, whichever comes first. High resolutions or slow inference can leave fewer frames available.
- The search checks that the rider and motorcycle move together and compares head detail at the original resolution. At most one additional frame per rider review goes through the local motorcycle and helmet detectors. It can become the first photo only when both detectors confirm the same subject and violation and the head crop scores higher. The original detection remains available. The incident time, plate lookup window and detection count stay tied to the original observations.
- With a single detection, nearby frames from within 0.35 seconds can also appear for comparison. A close-up based on tracking alone is labeled as a nearby frame. These images cannot count as additional detections or be approved for a citation. Changing the selected photo clears the inspection checkbox.
- An officer can dismiss a pending record without a plate. Verification and issuance require inspection of the rider photo and confirmation of the plate. A blur warning is advisory. An issued citation stores its approved JPEG with the record, so an officer can reopen it after normal evidence cleanup. Plate OCR uses a paired downstream camera in the same road direction when available. Single cameras, outages and dashboard video tests use the original matched motorcycle view. Check each proposed plate against the evidence.

## Camera and speed checks

The optional public helmet ONNX requires 640 × 640. The motorcycle checkpoint uses a 640-pixel long edge and stride-aligned rectangular padding. Its dynamic ONNX export retains this geometry. Keep the original models in place. See [measured performance and opt-in settings](PERFORMANCE_OPTIMIZATION_HANDOFF.md) before changing runtimes or sample cadence.

Mount the main camera securely so a rider's head and the motorcycle remain visible together through the approach. Aim to capture at least four clear images of each pass. The defaults request four frames per second per main camera and limit the CPU worker to four frames per second in total. Actual inference depends on the processor, frame size, scene and number of cameras. Faster dashboard playback does not imply faster model inference.

Check each main feed after a few passes. The dashboard shows completed analyses per second. The health response preserves `fps` and `source_fps` as the capture cadence of the last five analyzed samples. An inference warning appears when that mean interval exceeds the 1.5-second head window. Faster sampling can still miss short passes. Under load, live inference drops excess and stale samples. Offline replay evaluates each scheduled sample on the clip clock.

`DETECTION_OVERLAY=true` draws motorcycles in blue, tentative bare heads in yellow and confirmed ones in red. Compliant heads are green. Overlays older than 0.75 seconds are suppressed to avoid drawing on a different rider. An optional virtual line can restrict events to a crossing. Set `MOTORCYCLE_VIRTUAL_LINE_ENABLED=true` only after choosing the axis, direction and normalized position in `.env`. Use a fixed camera. Camera shake and panning can mimic vehicle motion.

## Measure field performance

1. Obtain authorized wide-angle clips from the intended location. Use raw, constant-frame-rate video without overlays. Include helmeted and bare-headed riders, passengers, pedestrians, bicycles, parked motorcycles, overlapping traffic, glare, night and rain as appropriate.
2. Log one row per rider pass with start and end times, rider or passenger, observed helmet status and visibility. Mark genuinely unreadable heads as uncertain. Reserve separate clips for final evaluation.
3. Run `python backend/replay.py road.mp4 --fps 4 > report.json`. The report lists raw detection counts, decision counts, processing speed and alert times. `confirmed_seconds` is when the rule fired. `evidence_seconds` is the selected image time. Add `--review-dir local/run-01` to save an HTML review, annotated sampled MP4, alert JPEGs and the same report. Choose a new directory for each run. Neither mode creates database records. Normal diagnostic logs may be written.
4. Match each alert to at most one labeled rider in its time interval. Count missed riders, false alerts and duplicates. Calculate precision as correct alerts divided by all alerts, and recall as detected bare-headed riders divided by all labeled bare-headed riders. Report sample counts and conditions separately. Review ambiguous matches by hand.
5. Repeat on the live host with all intended cameras. Compare alerts, speed and dropped passes against replay before choosing thresholds. Keep the human review step.

### Controlled checks for this build

Seven-frame test clips were made from annotated 480 × 480 tiles in the original repository. One tile with bare heads was translated horizontally to simulate motion and also repeated without movement. A helmeted tile was translated the same way. With both real detectors and four samples per second of video time, the results were one pending candidate in the moving bare-head example and zero in each control. These are software checks. They cannot establish road accuracy or real-time performance. The initial two-CPU runs here processed fewer than one sample per wall-clock second.

Keep camera frames local with `HELMET_DETECTION_MODE=local`. Older cloud modes can send images off the host. Limit evidence access and review the storage settings, retention periods and automatic cleanup before collecting data. The source package contains no original traffic images, trained models or past records.
