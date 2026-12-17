# iCapture System

A BSIT capstone for the Municipality of Odiongan Traffic Management System. iCapture flags possible motorcycle riders without helmets for a reviewer. It can work with one fixed wide-angle RTSP camera. A second camera and plate recognition are optional.

## Start on a new Windows laptop

Use an Intel or AMD 64-bit Windows laptop with Git, internet access, several GB of free space and a private, writable folder. Run these commands in PowerShell.

```powershell
git clone https://github.com/pheenn/icapture-system-p.git
cd icapture-system-p
.\Start-iCapture.bat
```

The first run prepares Python 3.11, CPU inference, the public models, OCR, the replay server and an empty local MariaDB database. Leave the window open. Sign in at [the dashboard](http://127.0.0.1:5000/) with the new `ADMIN_USERNAME` and `ADMIN_PASSWORD` from your private `.env`. Try **Footage tests** with a recording you have permission to use. Press **Ctrl+C** to stop. Double-click **Start-iCapture.bat** next time.

**Using Codex?** Open the cloned folder as the workspace. [AGENTS.md](AGENTS.md) gives Codex the project context. A useful first prompt is “Set up this fresh clone, verify the dashboard and tests, then tell me what needs my camera or recording. Keep all credentials private.”

Git carries the code and setup instructions. Each laptop gets fresh keys, a new login and empty histories. The original database, camera registrations, footage, evidence, model binaries and chat history stay off Git. For existing installations, other operating systems or interrupted downloads, use [the run guide](HOW_TO_RUN.md).

[Engineering handoff](HANDOFF.md) · [Install and run iCapture](HOW_TO_RUN.md) · [Models, calibration and field testing](docs/HELMET_SETUP.md)

See the [performance handoff and measured results](docs/PERFORMANCE_OPTIMIZATION_HANDOFF.md) for the current camera pipeline, backend comparisons, replay commands and limits. The live dashboard accepts private RTSP and multipart HTTP MJPEG sources. Logged review candidates still require human verification.

## Try a video on your laptop

1. Use the installation above or install 64-bit Python 3.11 and clone this project to a writable folder.
2. On Windows, double-click **Try-iCapture.bat**. On Linux or macOS, run `python3.11 try_video.py` from that folder.
3. Select a local video. The first run needs internet access for dependencies and the [public models](docs/HELMET_SETUP.md). Leave the terminal open while the clip processes.
4. A local review page opens with the annotated video and any alert images. Reopen it from `local/reviews/<run>/index.html`. To try another clip, run the launcher again.

This test uses your computer's CPU and needs no camera, database, IoT board or ChatGPT session. Keep the original clip and results private. See [setup and troubleshooting](HOW_TO_RUN.md) for command-line options and the separate live dashboard.

## Detection workflow

1. Each main camera submits timestamped frames to a short buffer. The worker processes retained frames in capture order for each camera. Uploaded footage keeps every scheduled sample until analysis finishes.
2. A helmet detector looks for explicit helmet and bare-head classes. A separate detector finds and tracks motorcycles.
3. The application tracks riders and passengers separately and keeps the best available measured view of each possible violation. A single clear positive head detection associated with a passing motorcycle can go to manual review after the rider leaves.
4. [Plate recognition](docs/PLATE_DEPLOYMENT_DEBUG.md) runs only for possible violations. It uses the paired plate camera when available, or the original motorcycle view for a single camera or an outage. [Dual Camera replay](HOW_TO_RUN.md#replay-test-on-the-dashboard) uses a separate synchronized plate recording and keeps results in test history.
5. A live candidate appears in **Pending review**. The officer checks the crop and confirms or corrects the suggested plate before a simulated owner lookup. Issuance also requires separate approval of the rider photo. The approved JPEG stays with the citation. Dashboard footage and replay results appear only in **Test alerts**.

## What has been checked

The tests cover model labels, camera freshness, motion, conflicting detections, short gaps, separate riders, repeat suppression, access to evidence and replay. Controlled clips made by shifting annotated stills exercised both real detectors. MySQL 8 checks covered the schema, upgrade, pending record, evidence retrieval and manual review.

On one short moving-camera clip, the public models flagged the foreground rider at the default sampling rate. Shifting the start by four frames or sampling once per second missed the same rider. The original helmet checkpoint was unavailable. The public model has **no measured accuracy for Odiongan**. Test on representative fixed-camera footage before field use.

## Project layout

| Path | Purpose |
| --- | --- |
| `AGENTS.md` and `HANDOFF.md` | Instructions for Codex, architecture, known limits and next experiments |
| `Start-iCapture.bat` | First setup and repeat launch for a new Windows x64 installation |
| `backend/app.py` | Flask app and capture, inference, logging and optional plate workers |
| `backend/setup_models.py` | Opt-in model download with pinned SHA-256 checks |
| `try_video.py` | Laptop setup, video selection and local review |
| `backend/replay.py` | Command-line video check with optional review export |
| `backend/modules/rider_pipeline.py` | Motion, rider association and review decisions |
| `backend/tests/` | Automated tests |
| `frontend/` | Administrator dashboard, camera registration and review |
| `database/schema.sql` | Empty database setup |
| `backend/apply_migration.py` | Upgrade an existing iCapture database |
| `data/` | Local evidence, archives and logs created at runtime |

## Privacy and project scope

Use only cameras and footage you are authorized to process. Protect the database, keys, images and logs. Do not publish historical evidence or local configuration. Adding ignore rules does not remove previously tracked files from Git history. The source package omits historical media, credentials, local runtime data and model binaries.

This project is for educational and research purposes. It uses Flask, OpenCV, Ultralytics YOLO and optional Tesseract OCR. The [model guide](docs/HELMET_SETUP.md) links to third-party licenses and training data credits. The optional LTO records and notifications in this project are simulations.
