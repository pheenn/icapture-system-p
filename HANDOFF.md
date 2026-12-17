# iCapture engineering handoff

## New laptop handoff · 17 December 2026

Open the repository root in Codex. [AGENTS.md](AGENTS.md) maps the source and the checks. On a fresh Windows x64 checkout use [Start-iCapture.bat](Start-iCapture.bat). The [run guide](HOW_TO_RUN.md#new-windows-dashboard) covers first login, startup options, recovery and manual installs. Use a clean clone for development. Keep the original installation private and intact.

**First task on the faster laptop** is to establish a reproducible CPU baseline. The original laptop used an Intel GPU with locally generated exports at times. Those exports, its driver, camera settings, database, clips, real evidence and credentials do not travel with Git. The public detector setup can be recreated. The original custom helmet checkpoint is unavailable. The [performance report](docs/PERFORMANCE_OPTIMIZATION_HANDOFF.md) and [machine audit](docs/audit/implicit-machine-state.md) describe the old laptop at specific dates. Their local paths, camera status, measurements and pre-fix observations are historical.

### What now works

- A single main camera supports private RTSP or HTTP MJPEG. The preview follows motorcycles and rider heads between AI samples. Only measured detections can supply citation evidence. A qualifying single photo can enter manual review at the end of a pass, even while the preview label was still **Checking**. Nearby comparison photos are ineligible for approval.
- Pending live reviews are journaled to disk before saving. Confirm the plate and approve the rider photo separately. Optional simulated owner lookup requires the demo tables. Dismissing removes a record from normal reports. Restoring returns it to pending. These actions do not release retention holds.
- **Footage tests** process scheduled samples and save private reviews for seven days. **Replay Test** runs one or two synchronized recordings through a local RTSP relay. Both use test history. The separate laptop launcher writes reports under `local/reviews/` without a database or expiry timer.
- Application startup pairs storage markers to one database and checks ownership. Preserve that relationship through any backup or restore. See [storage and recovery](docs/audit/recovery.md).

### Acceptance on the receiving machine

1. Run `.\Start-iCapture.bat -SetupOnly` once. In a separate shell run the [development checks](AGENTS.md#checks). Close that test shell before starting the app.
2. Run `.\Start-iCapture.bat`, sign in and check the authenticated health page. With no camera attached, confirm database health, both primary models and optional OCR readiness. A waiting camera state is expected.
3. Upload a short authorized clip under **Footage tests**. Verify the review plays, the test stays out of live reports and history reopens after Ctrl+C and a restart. An empty alert list alone says nothing about accuracy.
4. For a CPU comparison, save an authorized, unannotated, constant-frame-rate recording as `local/road.mp4`. Stop the dashboard to avoid resource contention. Run these commands in a fresh PowerShell window from the repository root.

```powershell
$py = '.\.venv\Scripts\python.exe'
$run = 'local/trial-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
& $py backend/replay.py local/road.mp4 --fps 4 --max-seconds 60 --review-dir $run
& $py backend/benchmark.py local/road.mp4 --tests CDE --sizes 640 --hz 4 --output "$run/latency.jsonl"
& $py backend/benchmark_stream.py local/road.mp4 --test F --seconds 20 --output "$run/stream.json"
```

Compare the same source hash, sample times, device, fallbacks, measured FPS and review decisions after each change. For compatible Intel hardware, try `OPENVINO_ENABLED=true` in the private `.env` with `MOTORCYCLE_BACKEND=auto` after the CPU run. Keep the original checkpoints. Verify actual backends in `/api/health` and compare the same inputs. Return to `OPENVINO_ENABLED=false` to use the CPU defaults. The Windows installer uses CPU PyTorch. CUDA requires a separate compatible environment and has not been verified here.

For the dashboard UI probe, install Node and resolve `playwright-core` locally. With Chrome's executable path in `CHROME_PATH`, run `node backend/tests/replay_controls.cjs`. The preview probe uses the stream benchmark's `--browser` flag. These are optional development checks.

### Transfer checks performed

A separate Windows checkout used a fresh 64-bit Python 3.11 environment and 67 packages. The launcher used cached packages, pinned model sources and verified ZIP files. All 322 Python tests passed with MediaMTX present. The reader-state, desktop/mobile replay controls and browser preview checks passed. A synthetic recording exercised the CLI review export and both benchmark commands above without a live database or camera.

A private MariaDB 11.4.14 instance started with 10 application tables and no cameras. The dashboard passed login, real CPU model initialization, plate inference, the English OCR probe, synthetic recording upload, review MP4 retrieval, shutdown and restart. The separate demo installer created 15 simulated owners and refused a repeat install.

The receiving laptop, an entirely uncached network installation, a live camera, real plate accuracy and field performance still need validation. Follow [the field evaluation guide](docs/HELMET_SETUP.md#measure-field-performance) on independently labeled passes. Keep a human reviewer in the loop.

## Reading an offline review

Open the new run's `index.html`. The silent MP4 shows every source frame up to the time limit, with the same display tracker as the dashboard. `--fps` selects the detector sampling rate. Each alert JPEG uses the measured boxes on the selected evidence frame, which can precede the frame that triggered the alert. The overlay time is the source timestamp.

Read `alerts` for each candidate's confirmation time, evidence time, track and confidence. `detections` counts boxes across frames, so it can count the same rider many times. Replay uses clip time. A slow replay can still analyze every selected frame, while live capture drops older queued frames under load.

## What changed since the audit

The [original audit](docs/audit/iCapture-helmet-audit.md) and [three-page PDF](docs/audit/iCapture-helmet-audit.pdf) describe [commit 376e654](https://github.com/Codieeee/icapture-system/tree/376e654dbfe83af387ce6451d6636255b8dafabc). Run the [historical check script](docs/audit/check_icapture.py) only against a separate checkout of that commit. Use pytest for this version.

| Original finding | Current behavior and entry points |
| --- | --- |
| Missing helmet weights silently triggered a generic detector | `backend/setup_models.py` checks download hashes and adapts the public ONNX export to a single frame. `backend/modules/helmet_detection.py` requires both named classes. A trusted `backend/models/yolov5/best.pt` takes priority over the public model unless `HELMET_MODEL_PATH` overrides it. |
| Camera setup and dashboard required a pair | One active main RTSP camera works on its own. See `backend/routes/cameras.py`, `backend/modules/ip_camera_manager.py` and `frontend/js/dashboard.js`. |
| Slow or repeated frames could change the motion decision | `LatestFrames` in `backend/modules/frame_sync.py` keeps bounded per-camera history. Sequence, generation, freshness and capture time control admission. |
| A single bare head could be attributed to a passing bike | `backend/modules/rider_pipeline.py` checks motorcycle association, motion and rider identity. Short passes can still produce a single-photo review. See `finish_reviews`, `backend/tests/test_passage.py` and `backend/tests/test_review_integrity.py`. |
| Ten missing database columns and a plate wait could interfere with saving | Use `database/schema.sql` for a fresh database or back up and upgrade an existing one with `python backend/apply_migration.py`. In `backend/app.py`, `analyze_pair` queues results and `save_pending` stores a rider and motorcycle crop before optional plate work. Late OCR cannot overwrite a manually entered plate or a dismissed record. |
| An online preview could mask a failed detector | Check `/api/health` and the dashboard for model failures, frame age, actual per-camera inference rate, slow processing and storage problems. |

## Earlier measurements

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

Use local detection and keep `.env`, keys, footage, screenshots, model weights and runtime records out of commits. The original audit referred to a different upstream repository. Do not import its historical evidence, old database or camera credentials into this project.

## Helmet checks and citation photos

- A rider can leave the camera view while the motorcycle is tracked and the helmet status still reads `Checking`. Skipped samples can leave too few clear views of the same head to confirm a violation during that pass.
- Every issued citation must include a clear photo from the cited rider's pass. For a helmet violation, the photo must show the rider's head and enough of the motorcycle for a reviewer to verify the violation and tell which rider it concerns. The photo can come from an earlier frame while the rider was still in view.
