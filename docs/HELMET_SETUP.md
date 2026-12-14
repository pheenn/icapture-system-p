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

`python backend/setup_models.py` downloads both artifacts over HTTPS, verifies their SHA-256 digests and refuses to overwrite differing files. Use `--motorcycle-only` to skip the public helmet model. To install on an offline host, copy the two **original** files named below to one folder and pass `--from-dir path/to/folder`. Review the upstream terms for your intended use and distribution.

| Original file | Source and terms | Pinned SHA-256 |
| --- | --- | --- |
| `helmet.onnx` | [Smolry/Helmet-classifer, YOLO11s](https://huggingface.co/Smolry/Helmet-classifer/tree/91e498a0a6bf2972ec52c36fc5ed0724341bc461), AGPL-3.0 per model card. The author credits [this Roboflow dataset](https://app.roboflow.com/smolry/helmet-detection_yolov8-8jenr/1/images). | `d7f1c2a38c341d55dae7478f3ba19a27ac2b3a6d4006cd843eebebbc5508888a` |
| `yolov5su.pt` | [Ultralytics v8.3.0 asset](https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov5su.pt), [Ultralytics licensing](https://www.ultralytics.com/license) | `054272ddbbb3035cea7ff6b97e5becea63d2cc57a4f06a2a8133f4d1a56e74ed` |

The pinned ONNX file expects a batch of eight. The installer changes the batch dimension and matching reshape constants to one, validates the graph and saves a separate local copy. The hash above applies to the download. A comparison on one annotated validation tile produced identical raw outputs for its original batch entry and the converted graph. This checks conversion on one input only.

## Interpret a candidate

- The default local detector requires positive `no_helmet` evidence at confidence 0.50 or higher. Confidence scores are model outputs. They do not measure the probability that a person committed an offense.
- A head must be large enough to review, plausibly positioned over a motorcycle and distinguishable from other candidate bikes. Overlapping, contradictory head labels are excluded. Riders and passengers have separate tracks.
- The default motorcycle check requires at least three observations over at least 0.75 seconds, travel of 0.60 median motorcycle widths, consistent direction and recent movement. The tracker uses acquisition times. A stationary motorcycle is intentionally excluded.
- Two consistent head observations must occur within the last three samples and 1.5 seconds for the same rider and bike, with compatible movement. One empty sample can bridge up to 0.5 seconds when the bike remains clear and moving. Missing model files, inference errors and a missing current bike cannot confirm a new alert.
- The best matching frame supplies the crop, score and timestamp. One alert is issued per continuing rider track. A lost track or a change in camera angle can still cause misses or duplicates. A rider entering and leaving in less than 0.75 seconds can be missed.
- Pending records can be reviewed and dismissed without a plate. Verification and issuance require a plate. Optional plate OCR uses a separate camera in the same road direction, a compatible `backend/models/plate/best.pt` and Tesseract. The plate camera is assumed to be downstream. A time window alone cannot identify the right vehicle in dense traffic. Manually confirm any proposed plate against evidence. This feature has no field validation here.

## Camera and speed checks

Mount the main camera securely so a rider's head and the motorcycle remain visible together through the approach. Aim to capture at least four clear images of each pass. The defaults request four frames per second per main camera and limit the CPU worker to four frames per second in total. Actual inference depends on the processor, frame size, scene and number of cameras. Faster dashboard playback does not imply faster model inference.

Check the dashboard after a few passes. The feed status shows the average rate over up to five analyzed samples, the latest decision and whether frames are recent. An inference warning appears if the mean interval exceeds the 1.5-second head window. Short passes can still be missed above this rate. If the feed is slow, test one main camera at a time, benchmark the target machine and consider accelerated hardware with a compatible model. The software skips queued old frames under load. For slower hardware, use recorded replay to evaluate each selected frame.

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
