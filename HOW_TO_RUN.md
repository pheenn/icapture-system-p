# Run iCapture

Run commands from the project root, the folder containing `backend` and `frontend`. Use 64-bit Python 3.11. The dashboard uses MySQL or MariaDB. For an existing deployment, read [storage, backup and restart](docs/audit/recovery.md) before setup or cleanup. This Windows installation runs its database and Python from the ignored `.artifacts` directory. Keep it intact.

## Quick laptop test

Extract the ZIP first. Use a writable location such as a folder under Documents. Keep your footage outside the repository or in the ignored `local/` folder. Choose a short constant-frame-rate video for the first test.

- **Windows** — Double-click `Try-iCapture.bat` or run `.\Try-iCapture.bat "C:\Videos\road.mp4"`. It tries the project environment first. New installations need 64-bit Python 3.11 with Tcl/Tk.
- **Linux or macOS** — Run `python3.11 try_video.py "/path/to/road.mp4"`. The file picker needs Tk. Pass a path if Tk is unavailable.

Selecting a clip starts setup. The launcher uses installed dependencies if they match, otherwise it creates or reuses the project's `.venv` and installs the pinned requirements there. It downloads missing [public weights](docs/HELMET_SETUP.md) and checks the downloads. Use the manual setup below for custom models or an offline installation. Local replay needs no login, API key, MySQL, webcam or plate camera.

The terminal prints progress. Inference can take longer than the video itself. When the review opens, press Play. The silent MP4 plays every frame at the source rate. Blue boxes follow motorcycles. Each rider's head box shows yellow for Checking, green for Helmet, red for No helmet or orange for Improper helmet. The detector samples four frames per second by default. The boxes follow visible subjects between samples. Each alert can include up to three photos without tracking graphics. Detection photos show the motorcycle and a close-up of the rider’s head from the same frame. If just one frame triggers an alert, the review can also show nearby frames for comparison only. Open any photo at full size. The printed timestamps refer to the original clip. A failed detector stops the run. A successful run with zero alerts can still contain missed riders.

Each successful run gets its own folder in `local/reviews/`. Open `index.html` again to replay it. If your browser blocks local files, open `review.mp4` in a media player and inspect the `alert-*.jpg` images and `report.json` directly. Add `--no-open` to save without launching a browser. No dashboard entries are created. Delete review folders when you no longer need them.

If setup stops, check that you have 64-bit Python 3.11, free disk space and internet access for setup. On Windows, check `.\.venv\Scripts\python.exe --version` if the environment already exists, or `py -3.11 --version` for a new setup. On Linux, install the Python venv package if your distribution supplies it separately. If a download fails, rerun the launcher after reconnecting. The manual commands below help isolate installation problems.

## Manual setup

For manual video replay alone, complete steps 1 and 2. Continue through step 5 for live camera monitoring.

## 1. Create a Python environment

On Windows PowerShell, use the Python launcher and the environment's executable.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

On Linux or macOS, activate the environment in your shell.

```sh
python3.11 -m venv .venv
. .venv/bin/activate
```

If PowerShell activation is disabled, substitute `.\.venv\Scripts\python.exe` for `python` in the following commands. For a CPU-only Linux or Windows host, first install the matching PyTorch CPU wheels. On macOS skip this command. For a CUDA host use compatible wheels from [PyTorch](https://pytorch.org/get-started/previous-versions/).

```sh
python -m pip install torch==2.0.1 torchvision==0.15.2 --index-url https://download.pytorch.org/whl/cpu
```

Install the remaining dependencies.

```sh
python -m pip install -r backend/requirements.txt
```

## 2. Install local detectors

Review [model sources and terms](docs/HELMET_SETUP.md). Install the helmet, motorcycle and plate detectors and check English OCR from the project root.

```sh
python backend/setup_models.py
```

For an existing installation with working helmet and motorcycle models, use the following commands. On Windows x64 the installer reuses a working Tesseract or installs a private copy in `local/ocr`. On other platforms install Tesseract with English language data first. Startup does not download models.

```sh
python backend/setup_models.py --plate-only
python backend/setup_plate.py
```

If you use a trusted custom helmet model, run `python backend/setup_models.py --motorcycle-only` and then the plate commands above. Use `--without-plate` for just the two public helmet and motorcycle models. See [plate setup and offline installation](docs/PLATE_DEPLOYMENT_DEBUG.md) for checks, camera selection and troubleshooting.

To check an authorized constant-frame-rate clip without a camera or database, replace the example path and run

```sh
python backend/replay.py "path/to/road.mp4" --fps 4 --max-seconds 60
```

The JSON report gives candidate times in seconds from the start of the clip. This command uses local models and does not create violation records or save images. For an annotated export, supply a new folder. Existing folders are protected against overwriting.

```sh
python backend/replay.py "path/to/road.mp4" --fps 4 --review-dir local/my-first-review
```

Open `local/my-first-review/index.html`. The HTML file uses the other files in the same folder. Keep them together.

## 3. Configure the dashboard

Copy `.env.example` to `.env` in the project root. Preserve any existing configuration. Set `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD` and `DB_NAME` for MySQL. Use the username and password of an existing database account that can access `icapture_db`. Use a database account with schema privileges when applying migrations.

Set a private `ADMIN_PASSWORD` for the dashboard. The administrator username defaults to `admin`. These values bootstrap the first login. The dashboard keeps subsequent changes in the installation’s private `data/runtime/admin.json` using a password hash. Changes invalidate other sessions. Preserve this file with the installation.

Generate two independent keys once. Put the first line in `SECRET_KEY` and the second in `CAMERA_CREDENTIAL_KEY`.

```sh
python -c "import secrets; from cryptography.fernet import Fernet; print(secrets.token_hex(32)); print(Fernet.generate_key().decode())"
```

Keep the camera key when upgrading. Replacing it makes existing stored camera passwords unreadable. Leave `FLASK_HOST=127.0.0.1` for a local dashboard. Keep the development server off the public internet.

## 4. Prepare MySQL

Start MySQL. This setup was checked with MySQL 8. For a new database, open a MySQL client from the project root using a database administrator account. Run the following in the MySQL prompt.

```sql
SOURCE database/schema.sql
```

Alternatively import `database/schema.sql` into an empty installation with a MySQL administration tool. The script creates `icapture_db`. Ensure the account configured in step 3 has access to that database.

The audited schema already has the required tables. Skip migrations for this update. For an older schema that needs an upgrade, stop the app, back up the database and media together, check `.env` and run only the upgrade command with a schema administrator. It adds missing columns, indexes and storage settings. It preserves older pending plate numbers as editable suggestions and clears their previous owner summaries. Previously confirmed numbers survive subsequent upgrades. The LTO demo is optional. The upgrade only changes demo contact data when explicitly run with `--include-simulation` against an installed LTO simulation.

```sh
python backend/apply_migration.py
```

The optional simulation installer `install_lto.bat` uses the configured database and refuses to overwrite existing simulation objects. Run it only on a dedicated demo installation.

## 5. Start monitoring

Stop the previous server gracefully before the first updated launch. On this Windows host, use `.\.venv\Scripts\python.exe -B backend\app.py` from the project root. The general command below assumes the project environment is activated.

```sh
python backend/app.py
```

1. Open [the local dashboard](http://127.0.0.1:5000/) and sign in using the credentials from step 3.
2. Under **Cameras**, select **Add camera** or edit the existing registration. Fill in the location and direction. Choose RTSP or HTTP MJPEG. Enter a private IP, the phone application's port and the path separately. Do not put a full URL or credentials in the path. Use HTTP only on a trusted private network because HTTP Basic credentials are not encrypted in transit.
3. Keep **Active** checked. Leave **Include a plate camera for OCR** unchecked for a single camera. Save and open the dashboard.
4. Check the detector status, including **Plate YOLO** and **Tesseract**, and wait for fresh camera frames. Open a **Pending** alert. Compare the plate crop with the rider and motorcycle, edit the number if necessary and choose **Confirm plate**. This requests a simulated LTO lookup. Leave uncertain plates unconfirmed. Inspect and approve the rider photo separately before verifying or issuing a citation.
5. In **Violations**, use **Mark as False Positive** or set the status to **Dismissed** and select **Update Status**. Both actions archive the citation and remove it from the active list, reports and report exports. To reopen it, select **Dismissed** in the status filter and choose **Restore**. The citation returns to **Pending Review** with its original detection date. Both decisions appear in the audit trail. Evidence keeps its existing retention settings.
6. Press Ctrl+C in the terminal to stop the server.

For startup problems, check the terminal and `GET /api/health`. The authenticated response includes recent feed timings and decision reasons. See [field checks](docs/HELMET_SETUP.md) before drawing any accuracy conclusions.

Run the automated tests with `python -m pytest -q`. They require neither a live camera nor MySQL.

### Check an Android feed

1. Use the same trusted LAN on both devices. Allow the phone app to use the camera, keep the app active and start its streaming server. Read the current address from the app. A prior IP can change. Do not expose the service through port forwarding.
2. In VLC choose **Media → Open Network Stream**. Enter the app's RTSP address, for example `rtsp://<phone-ip>:8554/live`, without embedded credentials. Use the exact HTTP video endpoint only for a multipart MJPEG app. A web control page or an occasional snapshot cannot supply a video stream. Check decoding and dropped frames in VLC's media statistics. Close VLC before a dashboard trial if the phone permits only one viewer.
3. On this Windows installation start the backend from the project root with `.\.venv\Scripts\python.exe backend\app.py` after the database and local models are ready. Stop an older instance gracefully first. The same server serves the dashboard. A separate frontend process is unnecessary. Keep existing credentials and keys. Sign in at [the local dashboard](http://127.0.0.1:5000/).
4. For the RTSP example set **Protocol** to **RTSP**, **Port** to `8554` and **Stream Path** to `live`. Use the application's actual values if different. Leave the optional plate camera unchecked unless a real second camera in the same direction is available. **Test Main** requests a reconnect. Wait for fresh decoded frames before concluding that the camera works.
5. Open [health](http://127.0.0.1:5000/api/health) in the signed-in browser. After warm-up, watch the same camera for at least a minute. In `camera.cameras[id]`, compare `capture_fps`, `preview_fps`, `preview_source_fps`, dimensions and `preview_clients`. `delivered_fps` aggregates server writes across viewers. In `detection.feeds[id]`, check `completed_fps`, `frame_age_p95_ms`, `inference_p95_ms` and `reason`. `models.runtime` reports actual backend and stage timings. Watch `queues.drop_reasons`, database health and `processing.counters`. Do not add rates from several cameras to describe a single one.
6. Aim the phone at a millisecond stopwatch. Photograph the real clock and the dashboard in the same shot at least ten times. Subtract displayed time from current time and compare with VLC using the same setup. This includes source buffering and browser delay. Backend frame age starts at successful decode. If both players show the same color corruption or delay, check the phone encoder, stream resolution, Wi-Fi, temperature and VLC caching before tuning inference.
7. Interrupt the phone stream for longer than `CAMERA_STALE_SECONDS`, restore it and verify that old boxes disappear, the reconnect count advances and fresh frames and AI results resume without reloading. For RTSP test TCP first. Try `RTSP_TRANSPORT=udp` only if supported, restart between trials and revert on loss or artifacts. An explicit `OPENCV_FFMPEG_CAPTURE_OPTIONS` override takes precedence. The HTTP reader expects multipart JPEG, direct private IP and a path without query parameters or redirects.
8. On an isolated test installation use authorized recorded or safely staged passes. Check a compliant rider, a noncompliant example from a recording, passengers, adjacent motorcycles, crossings, stops, re-entry, poor light, occlusion and distant heads. Inspect **Pending** after the pass closes. Verify the correct rider, motorcycle, original image time, classification, no duplicate and correct plate partner. Leave ambiguous plates unconfirmed. Check that the evidence reopens after restart. Avoid issuing citations for tests. **Footage tests** offers separate test records.

### Check live frame rates

The dashboard refreshes monitoring data every second. Its preview rate counts unique source frames. An overlay update can add another JPEG for the same frame. To check sustained rates over a minute, run this in PowerShell with the dashboard open. It reads the first registered main camera from the local health endpoint without opening a second camera connection.

```powershell
$healthUrl = 'http://127.0.0.1:5000/api/health'
$initial = Invoke-RestMethod $healthUrl
$entry = $initial.camera.cameras.PSObject.Properties | Where-Object { $_.Value.camera_type -eq 'wide_angle' } | Select-Object -First 1
if (-not $entry) { throw 'No main camera is registered.' }
$first = $entry.Value
$clock = [System.Diagnostics.Stopwatch]::StartNew()
Start-Sleep -Seconds 60
$last = (Invoke-RestMethod $healthUrl).camera.cameras.PSObject.Properties[$entry.Name].Value
$seconds = $clock.Elapsed.TotalSeconds
if (-not $last -or $last.decoded_frames -lt $first.decoded_frames) { throw 'Camera worker changed. Repeat the measurement.' }
foreach ($field in 'decoded_frames','preview_source_frames','encoded_frames','completed_frames') {
    [pscustomobject]@{ Counter = $field; PerSecond = [math]::Round(($last.$field - $first.$field) / $seconds, 2) }
}
$last | Format-List state,ai_state,frame_age_seconds,reconnect_count,skipped_backlog_frames,lag_reconnects
```

`STALLED` means the latest decoded image is too old for a new AI sample. The camera worker can still recover during this interval. A rising `skipped_backlog_frames` count means delayed frames were rejected before display and analysis. `lag_reconnects` counts reconnects caused by stalled reads or persistent backlog. When the phone is offline, check that its app is broadcasting at the registered address. Close VLC before timing the dashboard to avoid competing for the same phone stream.

For tuning and rollback see [the performance handoff](docs/PERFORMANCE_OPTIMIZATION_HANDOFF.md).

## 6. Test with a recording

### Replay Test on the dashboard

1. Keep the dashboard and database running. The Windows bundle at `local/camera-test/mediamtx.exe` has a pinned SHA-256 for MediaMTX 1.22.1 x64. The installer can also use an operator-managed `mediamtx` on PATH when the bundle is absent. The legacy loopback registration on port 8554 at `/test` is excluded from live processing. The Python requirements include FFmpeg. A registered test camera and a manually started RTSP server are unnecessary.
2. Open **Dashboard → Camera feeds → Replay Test**. For **Single Camera**, select **Choose Video** or use the default `local/camera-test/road.mp4`. For **Dual Camera**, choose the helmet recording under **1 Helmet detection** and the rear recording under **2 License plate**. Each selection is saved privately on the dashboard computer, shared by administrators and remembered across restarts. Changing one leaves the other two choices and the original files intact.
3. In **Dual Camera**, pause each preview at the same real-world event and select **Use current time**, or enter the times directly. **Auto-sync by sound** can suggest both times from distinctive audio in the first three minutes. Check the suggested frames and adjust either time as needed. If there is no clear sound match, use a visual cue visible in both views. The browser remembers times for each saved file. After a refresh, choose a file again if you need its local preview.
4. Check the start times. For example, a horn at 5 seconds in the helmet view and 8 seconds in the rear view starts the helmet video at zero and the rear video at 3 seconds. Keep the real travel time between camera positions. Aligning the rider's arrival at two different places would remove that delay.
5. Select **Start Replay**. iCapture prepares 12 fps H.264 streams up to 1280 × 720 each and starts a private MediaMTX listener on this computer. The first detector startup can take about a minute. The replay uses installed Intel GPU models when available and respects an explicit `OPENVINO_ENABLED=false` setting.
6. Watch one pass at the recorded speed or select **Stop Replay** to cancel. Dual replay plays the common interval and stops both feeds when either recording ends. For a flagged rider, iCapture checks the rear view starting at the first qualifying helmet observation, even if the best rider photo comes later. If two motorcycles could share the same plate capture window, iCapture leaves the plate unassigned.
7. **View last replay** opens the annotated video and private alerts under **Footage tests**. Dual reviews show the helmet view on the left and the plate view on the right. The seven-day test retention period applies to results. The selected files stay available until replaced.

Use the dashboard controls for private tests. A manual publisher to a registered camera such as `rtsp://127.0.0.1:8554/test` can still create live incidents. Live camera counts and connection warnings refer to registered cameras independently of the replay.

For a timing check, use recordings of the same pass and verify a shared event visually after auto-sync. Two separately staged passes can exercise the detectors and dashboard, but cannot verify that the rear plate belongs to the rider seen by the first camera. Compare any suggested number with the saved plate crop.

### Footage tests

Sign in and open **Footage tests**. Choose an MP4, MOV, M4V, AVI, MKV or WebM recording, then select **Start footage test**. The default upload limit is 500 MiB. Set `FOOTAGE_MAX_MIB` in `.env` to change it. On an existing installation, install the updated requirements and run the migration in step 4 first.

The recording plays at its original speed. **Playback** shows the source. **Tracked preview** shows the same view with motorcycle and rider boxes as detections arrive. Analysis processes every scheduled sample in order and can finish after playback ends. You can leave the page and reopen it to check progress. One recording runs at a time.

After completion, play or seek the review and open timestamped evidence for any flagged riders. A completed run with zero alerts still confirms that decoding, inference and export worked. **Footage tests** and dashboard **Replay Test** show the matched plate crop and any unconfirmed suggestion below the rider photos. Test results stay out of live violation reports, owner lookups, citations and notifications. Temporary working copies are removed when a run ends. Admins can delete results immediately, and the server removes remaining reviews and evidence after seven days.

To regenerate an older review with tracking between samples, upload the original recording again. Its previous review MP4 already contains the boxes drawn during that run.
