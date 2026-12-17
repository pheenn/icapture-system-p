# iCapture engineering handoff

For the current Windows host, live workers, model exports and benchmark evidence, start with the [performance handoff](docs/PERFORMANCE_OPTIMIZATION_HANDOFF.md). Historical results below refer to earlier builds.

**Start here.** The public helmet and motorcycle detectors have run on one real clip. Camera motion and sampling time affected the result. The [plate installation guide](docs/PLATE_DEPLOYMENT_DEBUG.md) covers the pretrained detector, English OCR, officer review and offline setup. Next, evaluate independently labeled passes from a fixed camera on the deployment hardware. No extra IoT board is needed.

## First run

For a laptop trial use `Try-iCapture.bat` on Windows or `python3.11 try_video.py` on Linux or macOS. Select a short video. The launcher sets up dependencies, installs missing public models and opens the results in `local/reviews/<run>/index.html`.

Use Python 3.11 in a virtual environment. Follow [HOW_TO_RUN.md](HOW_TO_RUN.md) for dependencies, MySQL and the dashboard. Check [the model guide](docs/HELMET_SETUP.md) for licenses, thresholds, calibration and evaluation. From the project root, after installing dependencies, run

```sh
python -m pytest -q
python backend/setup_models.py
```

For offline testing, create the ignored `local/` directory and place an authorized constant-frame-rate clip there as `road.mp4`. No database, live camera or administrator login is needed for replay.

```sh
python backend/replay.py local/road.mp4 --fps 4 --max-seconds 60 > local/report.json
```

To save a tracked review, append `--review-dir local/review-01` before redirecting stdout. Use a new folder each time. The silent MP4 shows every source frame up to the time limit, with the same display tracker as the dashboard. `--fps` selects the detector sampling rate. Each alert JPEG uses the measured boxes on the selected evidence frame, which can precede the frame that triggered the alert. The overlay time is the source timestamp.

Read `alerts` for each candidate's confirmation time, evidence time, track and confidence. `detections` counts boxes across frames, so it can count the same rider many times. Replay uses clip time. A slow replay can still analyze every selected frame, while live capture drops older queued frames under load.

## What changed since the audit

The [original audit](docs/audit/iCapture-helmet-audit.md) and [three-page PDF](docs/audit/iCapture-helmet-audit.pdf) describe [commit 376e654](https://github.com/Codieeee/icapture-system/tree/376e654dbfe83af387ce6451d6636255b8dafabc). Run the [historical check script](docs/audit/check_icapture.py) only against a separate checkout of that commit. Use pytest for this version.

| Original finding | Current behavior and entry points |
| --- | --- |
| Missing helmet weights silently triggered a generic detector | `backend/setup_models.py` checks download hashes and adapts the public ONNX export to a single frame. `backend/modules/helmet_detection.py` requires both named classes. A trusted `backend/models/yolov5/best.pt` takes priority over the public model unless `HELMET_MODEL_PATH` overrides it. |
| Camera setup and dashboard required a pair | One active main RTSP camera works on its own. See `backend/routes/cameras.py`, `backend/modules/ip_camera_manager.py` and `frontend/js/dashboard.js`. |
| Slow or repeated frames could change the motion decision | `LatestFrames` in `backend/modules/frame_sync.py` keeps the latest frame per camera. Capture sequence and time feed the motorcycle and rider trackers. |
| A single bare head could be attributed to a passing bike | `backend/modules/rider_pipeline.py` checks two consistent positive observations in three recent samples, shared motion and an unambiguous bike match. It tracks the driver and passenger separately. See `backend/tests/test_passage.py`. |
| Ten missing database columns and a plate wait could interfere with saving | Use `database/schema.sql` for a fresh database or back up and upgrade an existing one with `python backend/apply_migration.py`. In `backend/app.py`, `analyze_pair` queues results and `save_pending` stores a rider and motorcycle crop before optional plate work. Late OCR cannot overwrite a manually entered plate or a dismissed record. |
| An online preview could mask a failed detector | Check `/api/health` and the dashboard for model failures, frame age, actual per-camera inference rate, slow processing and storage problems. |

## What was verified

- 99 automated tests passed on Python 3.11. All dashboard JavaScript files passed Node syntax checks. The offline review was checked in Chromium over loopback at desktop and mobile widths. The Windows launcher and live dashboard still need testing on the target laptop.
- A 9.23-second moving-camera clip yielded one alert at 8.533 s from 37 samples at 4 samples/s. A shifted start of four source frames yielded no alert. A run at 1 sample/s also missed the foreground rider. The detector missed the visible head in ten consecutive samples and briefly labeled it as helmeted. The review export reproduced the default result. No private footage or images are included here.
- Both public weights downloaded successfully. On one comparison input the converted single-frame ONNX output matched the original batch entry exactly.
- [Three controlled replay reports](docs/audit/controlled-replays.json) used seven frames each at 4 FPS. A translated annotated still with bare heads yielded one alert at 0.75 s. A stationary version and a translated helmeted example yielded zero. The two-CPU test host processed 0.36–0.49 samples per wall-clock second. The 4 FPS setting is a sampling target.
- Separate disposable MySQL 8 checks covered the fresh schema, repeated migration, adding a plate camera later, pending save, protected JPEG retrieval and review. Real model output from the controlled moving sample reached a pending row. Verification without a plate was blocked. Dismissal prevented a later plate update.
- Plate detection and OCR passed a controlled check using a printed plate illustration. No field accuracy has been measured. The historical confusion matrix belongs to an earlier training run. Hardware capacity and performance in real traffic remain open.

## Next work in order

1. Capture fixed-camera passes with and without helmets, including passengers and nearby pedestrians. Label each pass independently. Compare timestamps with the JSON report and record false positives, missed riders and duplicates.
2. Repeat clips at several start offsets. Investigate missed rear views, track changes and whether motion qualifies at the same time as repeated head matches. Avoid tuning thresholds on the single demonstration clip.
3. Benchmark on the intended host. The initial cloud CPU runs were too slow for dependable live monitoring. Check measured sampling intervals on every active camera before changing motion or confidence thresholds. Compare any original checkpoint with the public model on the same held-out clips.
4. Test the live RTSP feed, the review screen and optional plate camera with the actual installation. Keep human review in place, especially when more than one motorcycle enters the plate camera view.

## Data handling

Use local detection and keep `.env`, keys, footage, screenshots, model weights and runtime records out of commits. The original repository already tracked 97 evidence JPEGs under `data/`. New ignore rules cannot remove existing files from Git history. Coordinate any removal or history rewrite with the owner. For another assistant without Git access, share a clean source export that omits `data/`, `.artifacts/`, training images and all secrets.

## Helmet checks and citation photos

- A rider can leave the camera view while the motorcycle is tracked and the helmet status still reads `Checking`. Skipped samples can leave too few clear views of the same head to confirm a violation during that pass.
- Every issued citation must include a clear photo from the cited rider's pass. For a helmet violation, the photo must show the rider's head and enough of the motorcycle for a reviewer to verify the violation and tell which rider it concerns. The photo can come from an earlier frame while the rider was still in view.
