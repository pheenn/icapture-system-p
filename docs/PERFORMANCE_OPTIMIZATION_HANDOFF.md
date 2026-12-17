# iCapture performance handoff

## 2026-12-16 · Android live retest

This retest supersedes the December 15 connectivity and restart notes. The phone delivered real 640×480 H.264 over RTSP/TCP during the tests below. The stream later stopped responding. The final dashboard server on loopback port 5000 has the fixes loaded and continues reconnecting. Preserve the registered endpoint and the user's environment settings.

### Live camera lag

With the dashboard camera worker paused to avoid a second RTSP reader, the phone advertised 30 FPS. Two exclusive OpenCV reads produced 500 frames in 18.19 s and 286 frames in 18.67 s after opening. The longest inter-frame gaps were 0.89 s and 2.70 s. Frames often arrived in bursts. On this Windows Python 3.11 installation the monotonic clock advances in 15.625 ms ticks. The first run had 335 tied timestamps and the second had 193. Two UDP trials flagged 35 of 257 and 34 of 285 frames as corrupt in PyAV. Keep TCP. A separate TCP open also timed out.

The worker now uses frame sequence for identity within a tick, wakes the renderer on new data, takes the newest frame at the configured rate limit and sends the MJPEG length and closing boundary with each image. It preserves earlier photo history during bursts. Clock regression, changed geometry, extended gaps and genuine disconnects still retire old evidence.

### FPS and AI completion

These are consecutive live trials with variable source delivery and machine load. They do not isolate a software speedup. An authenticated HTTP client read the real MJPEG response and sampled health approximately once per second. The revised code used a separate local Flask server, the registered phone, real CPU detectors and temporary review storage. No benchmark reviews were created.

| Measurement | Original 30 s | Revised 55 s |
|---|---:|---:|
| Driver reconnects during the interval | 0 | 0 |
| AI queue drops due to retired generations | 48 | 0 |
| Online health samples reporting AI waiting | 14 of 31 | 0 of 56 |
| HTTP JPEGs received per second | 6.99 | 14.56 |
| Longest gap at the HTTP client | 1.24 s | 0.73 s |
| Decodes per second from cumulative counters | Unavailable | 19.88 |
| Distinct source previews per second | Unavailable | 14.09 |
| Completed analyses per second | Unavailable | 0.91 |

During the revised trial, 1,093 decodes produced 775 distinct previews, 800 JPEG encodes and 50 accepted AI decisions over 54.986 s. The client also received the initially cached JPEG. Of 56 polls, 50 showed running and 6 showed degraded. The sampled reason was “No motorcycle”. The median of sampled decode-to-JPEG latencies was 16 ms. This excludes source buffering, transport to the laptop and browser display. A concurrent 10.01 s Chrome probe observed 170 image changes, a 416 ms maximum gap, one continuous image element and zero JavaScript errors. Host CPU readings reached 100%. No field rider accuracy or physical camera-to-screen latency was measured.

The dashboard polls once per second. Capture, distinct preview and AI rates use recent events over three seconds. The mean absolute differences against successive three-second counter deltas during this run were 0.25, 0.12 and 0.03 FPS respectively. HTTP writes can include overlay-only updates. A successful motorcycle check with no bike in view still counts as completed analysis. Helmet inference is gated by motorcycle observations.

### Interruptions and final verification

A separate 50 s ONNX CPU trial experienced two real reconnects, 20 stalled samples, eight offline or reconnecting samples and only 3.66 HTTP JPEGs/s. AI completed 46 analyses and returned to running after the interruptions. An overlapping 16 s browser probe saw 6.00 image changes/s with a 5.38 s maximum gap. This source variability prevents a fair CPU backend ranking. The normal dashboard keeps the existing CPU model configuration.

OpenCV sometimes returned a successful frame after a five-second read timeout with only 33 ms of source timestamp progress. The final guard discards those reads. For a sudden gap in arrival relative to advancing source timestamps, the worker drains late frames briefly and reconnects if it cannot catch up. Retry delays now cap at five seconds plus connection time. Replaying the recorded arrival and source timestamps triggered recovery on all three affected connections. The final guard was added after the live measurements above. The phone remained unreachable during the final dashboard check, so a fresh end-to-end test of this guard on the handset remains open. A separate recorded-input Chrome test passed the stall badge, return to online, one-second polling, uninterrupted main image, mobile width and simulated disconnect checks. The simulated disconnect caused one reconnect and the worker ended online.

The full suite passed 252 tests in 82.77 seconds with no failures or skips. JavaScript syntax and Git whitespace checks passed. The restarted dashboard reported active processing and healthy database access. The camera remained offline after 58 failed opens. No environment file or registration changes were made.

Local diagnostic logs and numeric samples are under the ignored `.artifacts/perf` folder. See `before-phone.json`, `live-after-initial.json`, `live-after-ort.json`, `live-after-ort-pts.json` and `final-dashboard-recovery.json`. For on-site validation follow [the phone procedure](../HOW_TO_RUN.md#check-an-android-feed).

## 2026-12-15 · Takeover

Keep the preview independent, minimize the age of frames admitted to inference and preserve measured rider evidence. Retain existing review rules, weights, dashboard, credentials and database.

- Base `d2b5f1a` on `codex/persistent-motorcycle-and-helmet-tracking`. Two local commits, no staging, 37 modified files, one deleted file and 24 untracked files at takeover. These include unrelated dashboard, storage, review, tracking and schema work. There is no separate Phase 1 commit. An ignored local snapshot under `.artifacts/performance-takeover` preserves runtime code and models for comparison, excluding .env and production records. No repository AGENTS.md found.
- Current baseline `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --tb=short --show-capture=no -ra --disable-warnings` passed 166 tests, zero failed or skipped, in 262.22 seconds. This supersedes historical counts. No controlled Phase 2 benchmark report was found.
- Confirmed per-feed round-robin depth 2, real decode timestamps, independent renderer and shared JPEG, model warm-up and thread limits. The live worker still bypasses stale rejection for buffered frames. One regression explicitly accepts 12-second-old queued input. Analyzed FPS reports source cadence. Both local AI caps are 4. Optional delayed plate selection loses partner identity. Shutdown can discard queued saves.
- OpenCode appears to have reached actual GPU startup. Pinned YOLOv5su COCO class 3 and batch-one public helmet ONNX are installed. A fixed 640 motorcycle ONNX and both FP16-compressed OpenVINO IRs exist. The running server reported both as openvino-gpu with one offline camera, healthy database, empty queues, and no decoded frames. No proof of parity. Static square padding differs from the Torch rectangle. Unattributed Intel kernel diagnostics in kernel.errors.txt need caution.
- Windows 11 x64 build 26300, Core i5-1155G7 (4 cores, 8 threads), 7.78 GiB OS-visible RAM. DXGI Iris Xe reports 128 MiB dedicated, 3985.65 MiB shared, driver 30.0.100.9864. Python 3.11.18, PyTorch 2.0.1+cpu, no CUDA, ORT 1.22.1 CPU/Azure, OpenVINO 2025.4.1 CPU/GPU. Installed pins match, including PyAV 16, OpenVINO and filelock. OpenCV 4.10 has FFmpeg, MSMF, DXVA and OpenCL, no GStreamer, eight default threads. Bundled imageio FFmpeg 7.1 decodes 15 H.264 frames via D3D11VA, QSV failed creating an MFX session (-9). This is a capability check only.
- The supplied Android RTSP endpoint refused the connection (Windows 10061). Only processed review videos and a camera-check fixture were found in the project. No clean labeled passes or plate detector were identified. Live validation, field accuracy, OCR and end-to-end camera latency remain unverified.
- Order of work: isolate benchmarks, fix stale frames and evidence lifecycle, harden camera and model recovery, expose truthful measurements, compare controlled trials, rerun regressions and document limitations. Do not restart the running dashboard or write benchmark data to the user's DB.

## Recovery and profiling milestones

- Live dequeue now checks monotonic arrival age, generation and invalid clocks before model work. Valid in-flight results may finish. Bounded counters separate overflow, memory, capacity, retirement and stale input. Legacy capture keeps decode clocks, matches by nearest monotonic time and never polls a cached image into a fresh sample.
- Camera workers retain shared previews, report actual completed operations and client throughput, clear stale histories, recover from failures and support explicit multipart HTTP MJPEG. Optional downstream plate work now checks both source identities and generations. Ambiguity leaves the plate for manual review. Accepted reviews drain on shutdown and failed persistence is retried three times total using one identifier and image.
- Generated exports are opt-in and verified by source hash, dependency versions, geometry, labels and artifact checksums. Use dynamic spatial dimensions to preserve the checkpoint's minimum-rectangle padding. The old static export changed two motorcycle samples. The new ORT and GPU variants matched the reference class/box sets on all 37 sampled frames at IoU ≥ 0.5. This checks agreement only. CPU ORT raw tensor comparisons also passed on eight frames. The 320 px setting created a second review and 416 px changed the evidence reason. Do not promote smaller inputs.
- Unpaced dynamic GPU replay reached 14.15 and 14.40 samples/s. Full paced runs were much slower and variable. One GPU run stopped after a preview error without a completed measurement. Its retry finished, without reproducing the error. Keep GPU opt-in and the original runtimes installed. The longer run uses CPU ORT. Results and remaining checks follow below.

## What changed and why

| Component | Before → current behavior | Measured impact or trade-off |
| --- | --- | --- |
| `backend/modules/frame_sync.py`, `video_capture.py`, `backend/app.py` | Poll-time USB timestamps and a buffered stale-frame bypass → original capture clocks, one fresh queued sample per camera by default, fair dequeue, reason counters, generation checks. Do not expire work that started fresh. | Less waiting under load, more explicitly counted drops. The temporal pipeline uses real measurements only. |
| `backend/modules/ip_camera_manager.py`, `display_tracker.py`, `backend/routes/cameras.py` | RTSP-only workers, retained stale plate history and indefinite MJPEG waits → protocol-specific readers, finite reads and reconnects, shared JPEG, time-bounded client waits, separate health, generation-safe history, and cheaper resizing. | On 12 recorded frames, median 1024→960 resize fell from 4.41 to 1.21 ms with linear interpolation. Median 640-wide tracking preprocessing fell from 2.79 to 1.42 ms by converting to grayscale first. Preview only. No change to model inputs or evidence. |
| `backend/utils/openvino_backend.py`, `inference_runtime.py`, both detector modules | Auto-selected static IR and partial fallback → opt-in dynamic motorcycle export, locked staging, checksums, device and label validation, same-frame fallback and measured model timings. | Corrected two extra detections from static padding. First compilation can take tens of seconds. A native process crash cannot be caught by Python fallback. |
| `backend/modules/rider_pipeline.py`, `violation_logic.py`, logging and plate workers in `backend/app.py` | Unbounded identity cache, optional OCR selected by pair alone, shutdown could discard accepted jobs → monotonic expiry, source-pinned OCR, scoped retries, review drain and visible failures. | Real evidence crops and disposable SQLite commits exercised. The normal four-second close timeout remains. Pending single-photo or mixed-reading candidates require human review. |
| `backend/utils/performance.py`, `windows_gpu.py`, `logger.py`, health route | Source spacing conflated with work rate, aggregate health hid partial failures → separate completion, acquisition, queue, processing and delivery clocks, bounded distributions, host/process CPU and Windows GPU counters. | No extra HTTP polling. First CPU/GPU interval or unsupported counters may be null. Windows measures busiest engine, and adapter memory is shared across applications. Console output escapes unsupported characters. |
| `frontend/index.html`, `frontend/js/dashboard.js`, `backend/config.py`, `.env.example` | RTSP-only form, aggregate FPS and all-stream refresh → per-feed status, revised defaults and targeted reconnection. | Real headless Chrome probe saw 135 distinct image changes in six seconds at 960×540. An unrelated camera change preserved the main image element. No horizontal overflow at 390 px. |
| `backend/benchmark*.py`, `backend/tests/dashboard_preview.cjs`, regression tests | No repeatable Phase 2 record → isolated capture, model, replay, crop, browser and concurrent-stream tests. | A looped recording and synthetic texture establish repeatability. Neither represents field traffic. |

## Controlled inference results

Recorded input was the local, already annotated 1024×576 H.264 review at 30 FPS, 277 frames, SHA-256 beginning `e940c2c0ad34`. Both runs used the same 37 timestamps at four samples per source second. Replay is **unpaced** and excludes model startup and video decoding for C–E. D runs on every sample, E invokes helmet inference only when motorcycles are observed. Detection matching is one-to-one by class at IoU ≥ 0.5. Agreement includes empty frames. The figures below show trial 1 / trial 2. Latencies are in ms. CPU is whole-host load and other tasks varied substantially. No GPU counters were collected for this first matrix.

| Test and execution path | Input | FPS | Median | p95 | Host CPU % | Agreement with reference |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| C · takeover Torch FP32 | 640 | 1.39 / 2.40 | 553 / 414 | 1504 / 599 | 100 / 100 | 13 boxes |
| C · takeover fixed OpenVINO GPU FP16 | 640 square | 12.89 / 6.88 | 69 / 97 | 99 / 328 | 100 / 100 | 35/37, 2 extra |
| C · Torch FP32 | 640 | 2.42 / 2.55 | 365 / 369 | 530 / 525 | 100 / 100 | 37/37 |
| C · Torch FP32 | 512 | 1.98 / 2.15 | 329 / 373 | 1182 / 920 | 100 / 100 | 28/37, 7 extra, 5 missing |
| C · Torch FP32 | 416 | 5.75 / 6.09 | 174 / 156 | 230 / 272 | 100 / 100 | 31/37, 4 extra, 4 missing |
| C · Torch FP32 | 320 | 7.26 / 8.14 | 125 / 122 | 288 / 172 | 99 / 99 | 28/37, 4 extra, 8 missing |
| C · dynamic ORT CPU FP32 | 640 | 6.03 / 6.51 | 154 / 154 | 224 / 199 | 100 / 100 | 37/37, all 13 boxes identical |
| C · dynamic OpenVINO GPU FP16 | 640 | 18.74 / 21.66 | 52 / 47 | 67 / 56 | 69 / 61 | 37/37, minimum IoU 0.992 |
| D · ORT CPU FP32 | 640 fixed | 2.71 / 1.99 | 365 / 485 | 456 / 633 | 94 / 100 | 15 boxes, 37/37 |
| D · OpenVINO GPU FP16 | 640 fixed | 25.38 / 20.99 | 39 / 48 | 48 / 52 | 61 / 93 | 37/37, minimum IoU 0.942 |
| E · takeover Torch + ORT | 640 | 2.88 / 0.61 | 283 / 1164 | 612 / 4139 | 96 / 100 | One review |
| E · takeover fixed GPU | 640 | 9.20 / 8.57 | 94 / 91 | 174 / 243 | 100 / 100 | One review |
| E · Torch + ORT | 640 | 1.93 / 1.80 | 393 / 542 | 1086 / 896 | 99 / 99 | One review |
| E · Torch + ORT | 512 + 640 | 2.66 / 2.88 | 275 / 239 | 694 / 701 | 98 / 97 | One review |
| E · Torch + ORT | 416 + 640 | 1.94 / 2.35 | 324 / 258 | 1513 / 838 | 100 / 100 | Changed to repeated detections |
| E · Torch + ORT | 320 + 640 | 3.85 / 3.06 | 162 / 122 | 649 / 1119 | 100 / 99 | Two reviews |
| E · ORT CPU FP32 | 640 | 2.71 / 3.10 | 205 / 199 | 876 / 651 | 100 / 100 | One review |
| E · dynamic GPU FP16 | 640 | 14.15 / 14.40 | 60 / 59 | 106 / 107 | 78 / 74 | One review |

- At 640 the same reviewed head and bike were selected at 1.500 s in the fixed-sample runs. The extra 320 review was at 2.267 s. No ground truth establishes which alerts are correct. The maximum ORT vs Torch raw difference over eight identical 1×3×384×640 inputs was 0.00293 box units and 0.0000141 class score. The largest matched post-NMS score difference was 0.000002 for ORT and 0.02056 for GPU motorcycles, 0.01618 for GPU helmets. FP16 describes compressed IR weights and the device hint. Individual operation precision was not inspected.
- Thread counts were Torch 2, ORT intra/inter 2/1, OpenCV 1. Separate ten-sample checks at Torch/ORT intra/inter/OpenCV of 1/1/1/1 and 3/3/2/2 gave 2.62 and 2.99 combined FPS. These short, different-load results do not justify raising the defaults. OpenVINO CPU FP32, plugin-managed threads, first 12 samples only, reached C/D/E 3.98/2.96/2.16 FPS, medians 238/344/365 and p95 355/412/1230 ms at 96–99% host CPU. It matched the first 12 reference sets.
- GPU pipeline experiments repeated the same samples twice. Sequential gating achieved 10.64/12.03 FPS. Running both detectors concurrently on all frames fell to 7.21/8.54. A padded union crop achieved 12.56/12.41 but lost seven gated head detections and the review in both runs. Reject both alternatives. Keep the existing light optical-flow tracker for display only. No fixed detection skipping, predicted evidence, new tracker or threshold changes. Sampling and occlusion already affect short passes.
- FP16 CPU, CUDA, TensorRT and DirectML were excluded from deployment comparisons because the installed local inference paths did not support them on this machine. INT8 was not calibrated or enabled. No clean calibration set was available. The fixed helmet model cannot be resized by changing an environment variable.


## Paced streams, live observations and stability

The standalone streamer decodes the same recording in a loop at up to 30 FPS and serves multipart JPEG over loopback. It uses the real camera, AI, rider, evidence and logging workers, with a disposable SQLite repository, local storage defaults and no OCR or production writes. The browser probe uses the actual dashboard assets, health handler and stream with isolated session, registration and other API fixtures. A raw HTTP viewer counts complete received JPEGs. Chrome samples changed 16×9 image thumbnails on animation frames, a lower bound on visible changes. No camera-to-browser clock was available. The test does not measure MySQL performance. Because frame sampling, start offsets and repeated passes vary, persisted counts from paced runs are diagnostic only.

| Metric | Historical original | Isolated Phase 1 | Takeover snapshot | Current reference | Current ORT option | Current GPU option |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Capture FPS | N/A | N/A | 30.00 | 29.80 | 29.75 | 28.65 |
| Encoded preview FPS | 12 | N/A | 21.65 | 20.25 | 21.25 | 20.15 |
| Distinct preview source FPS | N/A | N/A | N/A | 20.25 | 21.10 | 19.15 |
| One HTTP viewer, JPEG/s | N/A | N/A | 20.11 | 20.75 | 21.25 | 18.21 |
| AI completed FPS | 3.58 | N/A | 3.75 | 1.50 | 2.40 | 6.95 |
| Motorcycle call median, ms | N/A | N/A | N/A | 378 | 222 | 65 |
| Helmet call median, ms | N/A | N/A | N/A | 379 | 455 | 58 |
| Processing median / p95, ms | 250 / 375 | N/A | 94 / 240 | 383 / 1027 | 236 / 837 | 83 / 160 |
| Decode-to-inference age median / p95, ms | N/A | N/A | 390 / 500 | 141 / 243 | 125 / 266 | 63 / 141 |
| Reported historical queue age median / p95, ms | 1485 / 1610 | N/A | N/A | N/A | N/A | N/A |
| Dropped scheduled samples | N/A | N/A | 4 | 53 | 35 | 21 |
| Host / process CPU % | N/A | N/A | 79 / 22.7 | 99.2 / 46.0 | 96.7 / 50.6 | 93.4 / 29.9 |
| Host RAM % / process RSS MiB | N/A | N/A | 89.2 / 683 | 89.9 / 580 | 94.7 / 607 | 89.1 / 737 |
| GPU busiest engine % | N/A | N/A | N/A | 13.3 | 12.5 | 42.2 |
| Preview / JPEG quality | 640 wide / 60 | 640 wide / 75 configured | 640×360 / 75 | 640×360 / 85 | 640×360 / 85 | 960×540 / 85 |
| Pending rows including warm-up and drain | N/A | N/A | 2 | 1 | 0 | 1 |
| True camera-to-screen latency, detection accuracy and violation accuracy | N/A | N/A | N/A | N/A | N/A | N/A |

The historical column is user-supplied synthetic data, not directly comparable. No clean Phase 1 checkpoint exists. Other columns are 20 s paced trials, 4 s warm-up, with one camera and viewer. Capture and preview are medians of rolling rates. The first two profiles use four scheduled samples/s, ORT uses four, GPU uses eight. Takeover kept its static exports, depth 2 and automatic decoder threading. Current profiles use depth 1, two decoder threads, one OpenCV thread, and two threads per CPU model. The test harness also used one OpenCV thread for the snapshot. Model distributions include sample processing outside the steady-state window. The pre-final harness cleared counts immediately before priming system counters, so HTTP and AI counts can include a small startup interval. The final harness clears counts after priming.

- Compared with the snapshot, the GPU option gained 3.20 completed samples/s, lowered median/p95 age by 327/359 ms and increased preview width 50%. HTTP delivery fell 1.90 JPEG/s, host CPU increased 14.4 percentage points and 17 more scheduled frames were dropped. The conservative reference lost 2.25 AI FPS and lowered median/p95 age by 249/257 ms. The options change several settings together, so the comparison does not isolate a causal speedup from a single code edit.
- A repeated 24 s GPU trial at 960/85 delivered 23.42 JPEG/s, 6.46 AI FPS, 78/140 ms age and 40 drops. GPU utilization was 26.8% and adapter shared usage 711 MiB. One 640/85 GPU run terminated after a preview error without a report. Its retry reached 14.37 JPEG/s and 3.96 AI FPS, 94/177 ms age, with no repeated preview error. The cause of the termination is unresolved. A higher-load earlier 960/85 run at depth 2 delivered 15.77 JPEG/s and 2.91 AI FPS. Do not extrapolate the 14 FPS unpaced result to deployment.
- Critical path at 960/85 GPU, median/p95 ms including warm-up and drain in the 24 s run: paced read including wait 32.65/45.37, queue-only wait 62/125, motorcycle preprocessing 4.12/7.73, forward 48.19/98.38, postprocessing 2.67/6.13, helmet preprocessing 6.30/14.31, forward 39.47/48.96 and postprocessing 1.38/4.78. Model preprocessing includes normalization and color conversion. Rider association, tracking and confirmation were each under 0.5 ms at p95. Preview resize 2.49/4.29, track and draw 8.85/41.86, JPEG 11.20/15.16, decode-to-encoded 47/78 and WSGI resume 0.80/2.30. Evidence 29/76 and SQLite commit 3.59/6.46. Median evidence age at commit was 4.14 s, largely the pass closure window. Model processing and host contention dominate. These intervals overlap and must not be added.
- A · 277-frame file decoding without pacing reached 169.5 and 132.6 FPS. B · preview-only trials at requested rates 15, 25 and 30 delivered about 15, 23 and 27 JPEG/s. A 1280 cap retained native 1024×576. Two viewers at 960/85 received 22.88 and 22.98 JPEG/s. G · two main streams at requested 20 FPS reached 17.04 and 18.90 JPEG/s, 0.95 and 1.18 analyzed FPS, 126 drops and 515 ms age p95 at depth 2. One injected disconnect recovered.
- H · CPU ORT, 125 s, 640/85, two HTTP clients. Each received 21.0 JPEG/s. Median capture was 29.6 FPS, completed analysis 1.98 FPS, frame age 140/261 ms, 237 drops, maximum depth one. The injected read failure reconnected once. No remaining viewer threads, preview failures or transport errors. Process RSS ranged from 277 to 596 MiB, with first/last 20-sample medians of 550/306 MiB. Host CPU was 99.8%, RAM 89.2%. This short check cannot establish long-term stability.
- The initial 720p synthetic JPEG grid used 30 operations per cell per trial. Median encode times across the two trials ranged as follows. At 640 px, qualities 75/85/90 took 3.14–7.08 / 3.16–7.08 / 3.63–5.81 ms. At 960 px they took 7.83–19.91 / 7.30–19.83 / 7.94–17.22 ms. At 1280 px they took 16.46–21.12 / 14.24–16.50 / 13.41–17.16 ms. The 640 px payload grew from 42 to 59 to 79 kB. Quality 85 improved the existing setting while limiting bandwidth compared with 90. No subjective sharpness score was collected.
- **Live Android RTSP was briefly reachable on a later retry.** The active registration matched the supplied endpoint. Direct TCP opened in 1.83 s and reported 24 FPS at 640×480. After three seconds of warm-up, 131 successful decodes measured 12.17 FPS with 82/94 ms median/p95 spacing before a read failure. The running takeover dashboard had reported 12.1 decoded FPS and 14.4 encodes/s just before this test. A late overlay can cause another encode of the same image. The updated dashboard foregrounds distinct source sequences. Both paths then went to zero and the endpoint timed out. No evidence isolates the failure to the phone, LAN or a second viewer. No reason to upscale this source. A repeat live session is required.


## Final checks and configuration

The last regression run passed **225/225** in 91.64 s, with zero skipped and zero failures. The takeover baseline passed 166/166. The 59 additional cases cover camera transport, degraded-state transitions, delayed plate identity, teardown and retries, concurrent queues, invalid timestamps, fallback, artifact validation, per-model timings, crop coordinates and matching. The former twelve-second stale admission assertion now checks both rejection before inference and completion of an already valid in-flight frame. JavaScript syntax checks and `git diff --check` passed. Browser fixtures and hardware benchmarks are separate from pytest.

With the counter interval correction, the 20 s 960/85 GPU trial delivered **21.84 JPEG/s, 7.30 analyzed FPS, 63/141 ms frame age**, 12 drops, 29.8 decoded FPS, 21.7 encodes/s, 20.4 distinct source sequences/s, 71.9/134.0 ms processing, 76.7% host CPU and 84.2% RAM. A separate six-second Chrome observation with AI active detected 106 visible changes (17.65/s) at 960×540, no page errors and zero mobile overflow. A concurrent CPU stress trial while the real dashboard and raw phone stream were active fell to 0.10 AI FPS and 23.2 received JPEG/s at 100% host CPU. That was an overload condition. The 8–15 live AI goal was not sustained. The 720p goal requires a higher-resolution source. The 20–30 FPS preview goal was reached in some recorded trials. Latency from camera exposure through browser display remains unmeasured. Shifting the GPU replay by four source frames changed the result from one review to two, reinforcing the need for labeled passes at different sample offsets.

### Conservative defaults for the next start

These retain both original detector paths, confidence floors, evidence rules and four-sample cadence. Select this starting point where unvalidated inference changes are unacceptable. Its CPU rate is insufficient for dependable short-pass coverage on this host. The default is a compatibility setting, not a field-readiness claim.

```dotenv
HELMET_DETECTION_IMAGE_SIZE=640
MOTORCYCLE_DETECTION_IMAGE_SIZE=640
MOTORCYCLE_BACKEND=auto
OPENVINO_ENABLED=false
OPENVINO_DEVICE=GPU
OPENVINO_PRECISION=fp16
OPENVINO_AUTO_CONVERT=true
OPENVINO_COMPILE_CACHE=true
OPENVINO_ALLOW_CPU=false
PREVIEW_FPS=25
PREVIEW_JPEG_QUALITY=85
PREVIEW_MAX_WIDTH=640
DETECTION_OVERLAY=true
CAMERA_AI_FPS=4
CPU_AI_FPS=4
AI_QUEUE_DEPTH=1
AI_MAX_FRAME_AGE_SECONDS=1.0
CAMERA_STALE_SECONDS=10
CAMERA_OPEN_TIMEOUT_MS=5000
CAMERA_READ_TIMEOUT_MS=5000
RTSP_TRANSPORT=tcp
TORCH_THREADS=2
ONNX_THREADS=2
ONNX_INTER_THREADS=1
OPENCV_THREADS=1
FFMPEG_THREADS=2
```

- **Closest CPU export** — change only `MOTORCYCLE_BACKEND=onnx`. This matched the original boxes most closely and improved motorcycle throughput. The longer CPU trial still saturated the host.
- **Fastest tested candidate** — use `OPENVINO_ENABLED=true`, `MOTORCYCLE_BACKEND=auto`, `CAMERA_AI_FPS=8`, `CPU_AI_FPS=8`, `PREVIEW_MAX_WIDTH=960`. Retain the other defaults. Inspect the active backend and fallback counters after warm-up. Do not assume that eight scheduled samples means eight completions. This remains experimental pending field accuracy and extended GPU validation.
- **Rollback** — set `OPENVINO_ENABLED=false` and `MOTORCYCLE_BACKEND=torch`. Restart gracefully. Keep the selected trained checkpoints and valid caches. If an immutable generated bundle is invalid, use a fresh `OPENVINO_MODEL_DIR` for regeneration. Do not replace trained weights. No additional GPU package, driver or schema change was made. Existing user environment overrides still win.

### Reproduce from the project root in PowerShell

Use a new private output directory on every run. Run experiments sequentially on the same hardware and compare the same recording, sample timestamps and model hashes. The original app can contend for resources. Never use these commands to modify existing violation records.

```powershell
$py = '.\.venv\Scripts\python.exe'
$clip = 'local\reviews\persistent-tracking-final\review.mp4'
$out = Join-Path 'local' ('perf-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $out | Out-Null
$env:YOLO_OFFLINE = 'true'
$env:OPENVINO_ENABLED = 'false'
$env:MOTORCYCLE_BACKEND = 'torch'
& $py -m pytest -q -ra
& $py backend/benchmark.py $clip --tests ABCDE --sizes 640 416 512 320 --output "$out/torch.jsonl"
& $py backend/benchmark_parity.py $clip --output "$out/raw.json"
& $py backend/benchmark_stream.py $clip --test B --clients 2 --seconds 10 --output "$out/preview.json"
& $py backend/benchmark_stream.py $clip --test F --seconds 20 --output "$out/reference.json"
$env:MOTORCYCLE_BACKEND = 'onnx'
& $py backend/benchmark.py $clip --tests CDE --output "$out/ort.jsonl"
& $py backend/benchmark_stream.py $clip --test G --cameras 2 --seconds 22 --disconnect --output "$out/multi.json"
& $py backend/benchmark_stream.py $clip --test H --clients 2 --seconds 125 --disconnect --output "$out/stability.json"
$env:MOTORCYCLE_BACKEND = 'auto'
$env:OPENVINO_ENABLED = 'true'
$env:CAMERA_AI_FPS = '8'
$env:CPU_AI_FPS = '8'
$env:PREVIEW_MAX_WIDTH = '960'
& $py backend/benchmark.py $clip --tests CDE --output "$out/gpu.jsonl"
& $py backend/benchmark.py $clip --tests E --offset 4 --trials 1 --output "$out/offset.jsonl"
& $py backend/benchmark_experiments.py $clip --output "$out/crops.jsonl"
& $py backend/benchmark_stream.py $clip --test F --seconds 20 --output "$out/gpu-stream.json"
```

Use a fresh terminal for normal startup. The optional `--browser` switch uses Node with `playwright-core` resolvable from `NODE_PATH` and a local Chrome executable in `CHROME_PATH`. The local test used `.artifacts/browser-tools/node_modules` and installed Chrome. To compare the saved snapshot, use `--backend-dir .artifacts/performance-takeover/backend` with the old settings. The snapshot and original raw benchmark output in `.artifacts/perf` are ignored and machine-local. A new checkout needs its own authorized recording. See the [Android and VLC validation procedure](../HOW_TO_RUN.md#check-an-android-feed) and [field evaluation instructions](HELMET_SETUP.md#measure-field-performance).


## Final state and next actions

- The already-running, pre-change dashboard recovered once to 12.5 decoded and 11.6 preview FPS. The endpoint became unavailable again. A subsequent isolated 27 s live attempt with the revised GPU workers logged four failed opens, three reconnect attempts, zero decoded frames, AI waiting and no pending records. A final raw TCP check timed out and the pre-change dashboard also reported offline. This supersedes the initial reachability note. The two runtime calls in the isolated attempt were warm-ups on a local frame. There is no valid updated live AI, browser latency or phone reconnect measurement. Never count a connected socket as a working camera.
- Existing `.env`, trained checkpoints, registered cameras, database schema, unrelated working-tree edits and pre-existing dashboard process were preserved. No staging, commit, push, deployment or live database write was performed by the benchmark. The existing process continued its own normal operation. Restart gracefully to load the revised code. The current working tree includes the pre-existing uncommitted features and new tests and tools listed above.
- First priority is a steady phone stream with one viewer, followed by an isolated GPU soak under the same input and load as the CPU reference. Check memory pressure and native crash diagnostics before enabling GPU by default. Validate the physical downstream plate setup and real MySQL writes on a test installation. Collect consented, unannotated fixed-camera passes with independent rider, helmet, time and plate labels. Score one-to-one precision, recall, missed passes, duplicates and evidence identity separately from model agreement. Keep human review and the current thresholds. Production readiness remains unverified.
