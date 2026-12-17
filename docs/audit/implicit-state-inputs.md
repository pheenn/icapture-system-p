# iCapture environment inputs

[Audit findings, runtime state and recovery](implicit-machine-state.md) · 17 December 2026

This inventory covers **75 distinct literal names** in the application, setup and benchmark Python code. The [example](../../.env.example) assigns 48, mentions 3 in comments and omits 24. The local file defines 30, including one empty override. “Set” describes presence only. The default column describes the source code. No private values are copied.

[Configuration](../../backend/config.py#L16) loads the root `.env` without overriding the process environment. A value inherited by the launching terminal can win even when empty. A dash means no entry in that file. The installed variant of python-dotenv can also expand variable references. The checked file is `.env` only. There is no explicit loader for `.env.local`. Most results are cached at import. Changing a file later does not refresh these dictionaries, models, or the connection pool.

The inventory counts direct `os.getenv`, `os.environ.get`, `setdefault`, `pop` and the literal callers of `_bounded_env_number`, `_choice` and `_image_size` in `try_video.py` and non-test `backend/**/*.py`. It counts each name once even if several call sites use it. Child-only assignments, prefix filtering, JavaScript tools and libraries are listed separately below. Python line links refer to this working tree.

## Identity, server and data store

| Name | Default if missing | Example | Local file | Effect | Backend source |
| --- | --- | --- | --- | --- | --- |
| `ADMIN_USERNAME` | admin | set | set | Flask login identity | [config 519](../../backend/config.py#L519) |
| `ADMIN_PASSWORD` | empty | set | set | Required by the dashboard entry point | [config 520](../../backend/config.py#L520) |
| `SECRET_KEY` | new random key on import | set | set | Signs the session, including the CSRF token | [config 406](../../backend/config.py#L406) |
| `CAMERA_CREDENTIAL_KEY` | absent | set | set | Read by the Fernet helper on each encryption or decryption | [ip_camera_manager 107](../../backend/modules/ip_camera_manager.py#L107) |
| `DB_HOST` | localhost | set | set | Connection target | [config 60](../../backend/config.py#L60) |
| `DB_PORT` | 3306 | set | set | Integer conversion on import | [config 61](../../backend/config.py#L61) |
| `DB_USER` | root | set | set | Example uses an application account | [config 62](../../backend/config.py#L62) |
| `DB_PASSWORD` | empty | set | set | Database credential | [config 63](../../backend/config.py#L63) |
| `DB_NAME` | icapture_db | set | set | Several SQL scripts instead hardcode this schema | [config 64](../../backend/config.py#L64) |
| `FLASK_HOST` | 127.0.0.1 | set | set | Port 5000 is fixed in code | [config 402](../../backend/config.py#L402) |
| `FOOTAGE_MAX_MIB` | 500 | set | — | Integer, minimum 1, converted to bytes when Flask loads | [app 74](../../backend/app.py#L74) |
| `PRESERVE_ALL_EVIDENCE` | true | — | — | Seeds the hold on new live rows, independent of the SQL column default | [config 394](../../backend/config.py#L394) |

## Camera acquisition, scheduling and inference threads

| Name | Default if missing | Example | Local file | Effect | Backend source |
| --- | --- | --- | --- | --- | --- |
| `CAMERA_AI_FPS` | 4 | set | set | Camera sampling goal, CLI default and dashboard test sample rate | [config 433](../../backend/config.py#L433) |
| `CPU_AI_FPS` | 4 | set | set | Shared live worker start limit without CUDA, also used in CPU upload analysis | [config 450](../../backend/config.py#L450) |
| `AI_MAX_FRAME_AGE_SECONDS` | 1 | set | — | Checked at managed submission and live dequeue | [config 444](../../backend/config.py#L444) |
| `AI_QUEUE_DEPTH` | 1 | set | — | Per-camera history, bounded to 1–12 | [config 453](../../backend/config.py#L453) |
| `PREVIEW_FPS` | 25 | set | — | Preview rate limit | [config 436](../../backend/config.py#L436) |
| `PREVIEW_MAX_WIDTH` | 640 | set | — | Live preview width limit | [config 441](../../backend/config.py#L441) |
| `PREVIEW_JPEG_QUALITY` | 85 | set | — | Live MJPEG quality | [config 437](../../backend/config.py#L437) |
| `DETECTION_OVERLAY` | true | set | set | Live drawing switch | [config 443](../../backend/config.py#L443) |
| `CAMERA_STALE_SECONDS` | 10 | set | — | Decoded image freshness and stream retirement | [config 470](../../backend/config.py#L470) |
| `CAMERA_OPEN_TIMEOUT_MS` | 5000 | set | — | Reader open budget | [config 467](../../backend/config.py#L467) |
| `CAMERA_READ_TIMEOUT_MS` | 5000 | set | — | Read timeout and backlog handling | [config 468](../../backend/config.py#L468) |
| `RTSP_TRANSPORT` | tcp | set | — | Fallback for the OpenCV process option | [config 466](../../backend/config.py#L466) |
| `OPENCV_FFMPEG_CAPTURE_OPTIONS` | set if absent | — | — | Manager sets RTSP transport, CLI replay removes it, benchmarks also modify it | [benchmark 211](../../backend/benchmark.py#L211), [benchmark_stream 123](../../backend/benchmark_stream.py#L123), [replay 113](../../backend/replay.py#L113), [ip_camera_manager 46](../../backend/modules/ip_camera_manager.py#L46) |
| `FFMPEG_THREADS` | 2 | set | — | OpenCV decoder where supported, zero delegates | [config 463](../../backend/config.py#L463) |
| `OPENCV_THREADS` | 1 | set | — | Process-wide, CLI replay pins one independently | [config 462](../../backend/config.py#L462) |
| `TORCH_THREADS` | 2 | set | — | Torch intra-op threads on CPU | [config 457](../../backend/config.py#L457) |
| `ONNX_THREADS` | 2 | set | — | ONNX Runtime session intra-op threads | [config 460](../../backend/config.py#L460) |
| `ONNX_INTER_THREADS` | 1 | set | — | ONNX Runtime session inter-op threads | [config 461](../../backend/config.py#L461) |

## Detectors, motion and acceleration

| Name | Default if missing | Example | Local file | Effect | Backend source |
| --- | --- | --- | --- | --- | --- |
| `HELMET_DETECTION_MODE` | local | set | set | Unified live detector selection | [config 173](../../backend/config.py#L173) |
| `HELMET_MODEL_PATH` | automatic | set | empty | Empty selects custom PT first, otherwise installed public ONNX | [config 201](../../backend/config.py#L201) |
| `HELMET_DETECTION_IMAGE_SIZE` | 640 | set | set | Local ONNX is always 640, PT uses the configured size | [config 203](../../backend/config.py#L203) |
| `MOTORCYCLE_DETECTION_IMAGE_SIZE` | 640 | set | set | Also changes the export identity | [config 158](../../backend/config.py#L158) |
| `MOTORCYCLE_MOTION_SECONDS` | 0.75 | set | set | Motion observation interval | [config 105](../../backend/config.py#L105) |
| `MOTORCYCLE_VIRTUAL_LINE_ENABLED` | false | set | set | Enables line gating and removes the single-view shortcut | [config 127](../../backend/config.py#L127) |
| `MOTORCYCLE_VIRTUAL_LINE_AXIS` | y | set | set | Normalized axis | [config 129](../../backend/config.py#L129) |
| `MOTORCYCLE_VIRTUAL_LINE_POSITION` | 0.62 | set | set | Normalized crossing position | [config 130](../../backend/config.py#L130) |
| `MOTORCYCLE_VIRTUAL_LINE_HYSTERESIS` | 0.015 | set | set | Crossing dead band | [config 132](../../backend/config.py#L132) |
| `MOTORCYCLE_VIRTUAL_LINE_DIRECTION` | either | set | set | Permitted direction | [config 136](../../backend/config.py#L136) |
| `TEMP_BYPASS_MOTORCYCLE_GATE` | false | — | — | When enabled, shared model readiness fails | [config 248](../../backend/config.py#L248) |
| `TEMP_FORCE_RECORDED_VIOLATION_TYPE` | original | — | — | Other values fail shared model readiness | [config 241](../../backend/config.py#L241) |
| `MOTORCYCLE_BACKEND` | auto | set | set | Torch, ONNX or OpenVINO selection with fallback | [config 464](../../backend/config.py#L464) |
| `OPENVINO_ENABLED` | false | set | set | Absent allows dashboard replay to try prebuilt GPU models, explicit false blocks that | [config 485](../../backend/config.py#L485) |
| `OPENVINO_DEVICE` | GPU | set | set | Requires a matching installed plugin and device | [config 486](../../backend/config.py#L486) |
| `OPENVINO_ALLOW_CPU` | false | set | — | Also needed for a requested OpenVINO CPU target | [config 494](../../backend/config.py#L494) |
| `OPENVINO_PRECISION` | fp16 | set | set | IR weight precision and bundle identity | [config 487](../../backend/config.py#L487) |
| `OPENVINO_AUTO_CONVERT` | true | set | set | Controls IR creation outside dashboard replay | [config 488](../../backend/config.py#L488) |
| `OPENVINO_COMPILE_CACHE` | true | set | set | Controls the process-wide OpenVINO Core wrapper | [config 491](../../backend/config.py#L491) |
| `OPENVINO_MODEL_DIR` | backend/models/generated/openvino | — | — | Generated IR and exported motorcycle ONNX | [config 497](../../backend/config.py#L497) |
| `OPENVINO_CACHE_DIR` | backend/models/generated/cache | — | — | Compiled kernel cache | [config 500](../../backend/config.py#L500) |

## Plate capture and OCR

| Name | Default if missing | Example | Local file | Effect | Backend source |
| --- | --- | --- | --- | --- | --- |
| `PLATE_MODEL_PATH` | backend/models/plate/best.pt | comment | — | Empty uses the default | [config 320](../../backend/config.py#L320), [setup_plate 102](../../backend/setup_plate.py#L102) |
| `PLATE_DETECTION_ENABLED` | model file exists | comment | — | Explicit false disables automatic loading | [config 322](../../backend/config.py#L322) |
| `PLATE_DETECTION_IMAGE_SIZE` | 640 | — | — | Plate model input | [config 325](../../backend/config.py#L325) |
| `PLATE_DETECTION_CONFIDENCE` | 0.50 | set | — | Detection threshold | [config 324](../../backend/config.py#L324) |
| `PLATE_OCR_CONFIDENCE` | 0.50 | set | — | Recognition threshold | [config 311](../../backend/config.py#L311) |
| `PLATE_CROP_PADDING_RATIO` | 0.05 | — | — | Crop padding | [config 327](../../backend/config.py#L327) |
| `PLATE_OPENCV_FALLBACK` | false | set | set | Optional contour candidate path, live scheduling still requires a plate model | [config 331](../../backend/config.py#L331) |
| `PLATE_SAVE_FULL_FRAME_FALLBACK` | true | — | — | Direct recognizer save path only, current workers require one detected region | [config 335](../../backend/config.py#L335) |
| `PLATE_EVENT_WAIT_TIMEOUT_SECONDS` | 10 | — | — | Downstream arrival window | [config 341](../../backend/config.py#L341) |
| `PLATE_PRE_DETECTION_CAPTURE_SECONDS` | 1 | — | — | History preceding plate detection | [config 347](../../backend/config.py#L347) |
| `PLATE_POST_DETECTION_CAPTURE_SECONDS` | 1.5 | — | — | Additional time following plate detection | [config 345](../../backend/config.py#L345) |
| `TESSERACT_CMD` | discovery | comment | — | Override, bundled OCR, PATH, then platform-specific paths | [config 265](../../backend/config.py#L265), [setup_plate 26](../../backend/setup_plate.py#L26) |
| `TESSDATA_PREFIX` | inherited | — | — | Bundled probe supplies local/ocr/share/tessdata only when unset | [plate_recognition 30](../../backend/modules/plate_recognition.py#L30) |

## Optional cloud branch and tooling

| Name | Default if missing | Example | Local file | Effect | Backend source |
| --- | --- | --- | --- | --- | --- |
| `ROBOFLOW_API_KEY` | empty | — | — | Hybrid client remains local without a key | [config 178](../../backend/config.py#L178), [helmet_detection_roboflow 212](../../backend/modules/helmet_detection_roboflow.py#L212) |
| `ROBOFLOW_WORKSPACE` | source constant | — | — | Workflow URL component | [config 179](../../backend/config.py#L179) |
| `ROBOFLOW_WORKFLOW_ID` | source constant | — | — | Workflow URL component | [config 180](../../backend/config.py#L180) |
| `ROBOFLOW_NUTSHELL_CONFIDENCE` | 0.50 | — | — | Cloud prediction threshold | [config 182](../../backend/config.py#L182) |
| `ROBOFLOW_MIN_INTERVAL_SECONDS` | 0.50 | — | — | Monotonic throttle per hybrid detector | [config 185](../../backend/config.py#L185) |
| `ROBOFLOW_UPLOAD_MAX_DIMENSION` | 640 | — | — | Upload resize | [config 189](../../backend/config.py#L189) |
| `ROBOFLOW_UPLOAD_JPEG_QUALITY` | 70 | — | — | Upload quality | [config 191](../../backend/config.py#L191) |
| `ROBOFLOW_REQUEST_TIMEOUT_SECONDS` | 8 | — | — | HTTP timeout | [config 193](../../backend/config.py#L193) |
| `ROBOFLOW_FAILURE_BACKOFF_SECONDS` | 15 | — | — | Failure recovery delay | [config 195](../../backend/config.py#L195) |
| `ROBOFLOW_PROJECT` | standalone demo default | — | — | Only the standalone Roboflow module reads this | [helmet_detection_roboflow 213](../../backend/modules/helmet_detection_roboflow.py#L213) |
| `YOLO_OFFLINE` | inherited | — | — | Benchmark defaults and launcher child, no forced value in dashboard startup | [benchmark 212](../../backend/benchmark.py#L212), [benchmark_experiments 108](../../backend/benchmark_experiments.py#L108), [benchmark_parity 90](../../backend/benchmark_parity.py#L90) |

## Other process inputs and writes

| Source | Effect |
| --- | --- |
| [Laptop launcher](../../try_video.py#L69) | The selected interpreter's package metadata, platform, pip configuration, indexes, certificates, caches and network determine installation. The replay child gets `YOLO_OFFLINE=true` and `YOLO_AUTOINSTALL=false`. These do not apply to setup or an independently started dashboard. Tk availability and the registered browser affect interactive use. |
| [OCR setup](../../backend/setup_plate.py#L34) | Assigns `MAMBA_ROOT_PREFIX` to a private cache for the child. Needs writable temporary directories, micromamba, the Windows lock file and either package downloads or a complete offline set. |
| [Relay](../../backend/modules/live_replay.py#L95) and [review export](../../backend/modules/replay_review.py#L96) | The relay filters inherited `MTX_*` names and writes a temporary MediaMTX configuration. FFmpeg children otherwise inherit the environment. The installed imageio-ffmpeg considers `IMAGEIO_FFMPEG_EXE`, its bundled binary, a prefix binary and PATH. `IMAGEIO_FFMPEG_NO_PREVENT_SIGINT` affects its process helper. |
| [Stream benchmark](../../backend/benchmark_stream.py#L288) | Overrides `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` and `YOLO_OFFLINE`. Uses a temporary SQLite repository and patches storage settings. Other benchmark entry points can select a backend directory or mutate the shared inference configuration. Separate processes avoid leaking these changes. |
| [Browser probes](../../backend/tests/dashboard_preview.cjs#L3) and [replay probe](../../backend/tests/replay_controls.cjs#L1) | Need Node, resolvable `playwright-core` and a browser. `CHROME_PATH`, `NODE_PATH` or local module resolution, `REPLAY_SCREENSHOTS` and `REPLAY_TEST_VIDEO` can change what runs or what gets saved. |
| Runtime libraries | The installed Ultralytics package reads `YOLO_CONFIG_DIR`, `YOLO_OFFLINE` and `YOLO_AUTOINSTALL`, locates user settings and can perform DNS checks on import. `APPDATA`, home/config locations, `MPLCONFIGDIR`, Torch caches, temporary paths and write access affect library state. A DNS lookup is separate from an image upload. |
| Process and host | PATH, the Python launcher registry, venv prefix, import path, working directory, encodings, timezone, network/proxy configuration, GPU drivers, accelerator visibility and thread variables such as `OMP_NUM_THREADS` influence runtime behavior. These are dependency surfaces, not a claim that every variable is set. |

## Parsing details that change outcomes

- [Bounded numbers and choices](../../backend/config.py#L21) clamp or default many tuning inputs. Image sizes must be multiples of 32 from 32 to 1920. Several motion, plate and cloud settings instead use direct numeric conversion. For example, a malformed cloud timeout can break configuration import in local mode. A malformed database port can break CLI replay before any database use.
- Boolean formats vary. Plate enablement, preservation, overlay and the virtual line compare lowercased text with `true`. Several OpenVINO switches also accept `1`, `yes` or `on`. For example, `PRESERVE_ALL_EVIDENCE=1` resolves to false.
- [Readiness checks](../../backend/modules/frame_analysis.py#L7) reject the temporary recording overrides in the live, upload and dashboard replay pipelines. [Direct CLI replay](../../backend/replay.py#L115) constructs local detectors and calls the rider pipeline without that readiness helper. The temporary names alone are not evidence of a live bypass.
- [Hybrid detection](../../backend/modules/helmet_detection_unified.py#L48) can send JPEG frames to a remote workflow when enabled and keyed. The separate `roboflow` branch requests `project_name` and `version`, absent from the supplied configuration, catches initialization failure and falls back to local. The standalone demo's `ROBOFLOW_PROJECT` does not populate those fields.
