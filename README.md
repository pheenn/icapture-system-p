# iCapture System

A BSIT capstone for the Municipality of Odiongan Traffic Management System. iCapture flags possible motorcycle riders without helmets for a reviewer. It can work with one fixed wide-angle RTSP camera. A second camera and plate recognition are optional.

[Start here for the engineering handoff](HANDOFF.md) · [Install and run iCapture](HOW_TO_RUN.md) · [Models, calibration and field testing](docs/HELMET_SETUP.md)

## Detection workflow

1. Each main camera submits new frames with a capture time and sequence number. The worker processes the latest available frame per camera.
2. A helmet detector looks for explicit helmet and bare-head classes. A separate detector finds and tracks motorcycles.
3. The application checks whether the head is plausibly above the same moving motorcycle across multiple frames. It tracks riders and passengers separately. A missing helmet prediction alone cannot start an alert.
4. A confirmed candidate produces a pending record and an image showing the selected rider and motorcycle. The optional plate worker operates after that save. The operator must review the record and verify any plate before issuing a citation.

## What has been checked

The tests cover model labels, camera freshness, motion, conflicting detections, short gaps, separate riders, repeat suppression, access to evidence and replay. Controlled clips made by shifting annotated stills exercised both real detectors. MySQL 8 checks covered the schema, upgrade, pending record, evidence retrieval and manual review.

The original helmet checkpoint and representative raw camera footage were unavailable. The optional public model has **no measured accuracy for Odiongan**. Confirm performance on the intended hardware and test with authorized footage before field use. A camera preview can be online even if inference is too slow.

## Project layout

| Path | Purpose |
| --- | --- |
| `backend/app.py` | Flask app and capture, inference, logging and optional plate workers |
| `backend/setup_models.py` | Opt-in model download with pinned SHA-256 checks |
| `backend/replay.py` | Local video check without MySQL or stored evidence |
| `backend/modules/rider_pipeline.py` | Motion, rider association and review decisions |
| `backend/tests/` | Automated tests |
| `frontend/` | Administrator dashboard, camera registration and review |
| `database/schema.sql` | Empty database setup |
| `backend/apply_migration.py` | Upgrade an existing iCapture database |
| `data/` | Local evidence, archives and logs created at runtime |

## Privacy and project scope

Use only cameras and footage you are authorized to process. Protect the database, keys, images and logs. Do not publish historical evidence or local configuration. Adding ignore rules does not remove previously tracked files from Git history. The source package omits historical media, credentials, local runtime data and model binaries.

This project is for educational and research purposes. It uses Flask, OpenCV, Ultralytics YOLO and optional Tesseract OCR. The [model guide](docs/HELMET_SETUP.md) links to third-party licenses and training data credits. The optional LTO records and notifications in this project are simulations.
