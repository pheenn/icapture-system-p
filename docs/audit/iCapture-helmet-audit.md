# Motorcycle helmet detection in iCapture

> **Historical baseline.** These findings describe the code before the fixes. See the [current handoff](../../HANDOFF.md) for implementation status and the [controlled replay results](controlled-replays.json) for the updated pipeline.

Audited 14 December 2026 · [Codieeee/icapture-system at 376e654](https://github.com/Codieeee/icapture-system/tree/376e654dbfe83af387ce6451d6636255b8dafabc)

iCapture already checks for a bare head on a moving motorcycle. The README setup leaves three gaps in a fresh install — trained weights, an active camera feed and required database columns.

### 01  Restore the trained detector before adjusting thresholds

The local loader expects `backend/models/yolov5/best.pt`. Neither the checkout nor GitHub Releases supplied it. When missing, the loader requests generic COCO weights. They can detect people and motorcycles but have no helmet classes. Renaming those weights to `best.pt`, as the README suggests, cannot add the missing classes.

[Helmet loader, lines 103–128](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/helmet_detection.py#L103-L128) · [Local classes and settings](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L173-L189) · [README fallback](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/README.md#L380-L387)

### 02  Verify the main camera and motorcycle model

The RTSP manager reads active cameras with an IP address. Only `wide_angle` feeds enter helmet inference. The sample rows use USB indices and have no IP, while the legacy camera list is empty. The expected `backend/yolov5su.pt` is also absent. Provision trusted COCO weights locally for offline use and verify class 3 means motorcycle.

[Camera startup](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/ip_camera_manager.py#L264-L275) · [Feed selection](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/ip_camera_manager.py#L435-L457) · [Camera defaults](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L50-L55) · [Seed rows](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/database/schema.sql#L134-L138) · [Motorcycle model](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L411-L451)

### 03  Check that a confirmed event reaches the dashboard

The insert uses 21 columns. Ten are absent from the base `violations` table, including `tracking_id`. Four come from the LTO simulation and six from storage migrations. A schema-only install can lose a valid event at this step. Verify migrations on a test database and confirm that a pending row can be saved with no plate number.

[Base table](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/database/schema.sql#L11-L44) · [Insert statement](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/database.py#L153-L173) · [LTO columns](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/database/lto_simulation.sql#L280-L284) · [Storage columns](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/database/storage_migration.sql#L15-L67)

### What the archived validation results show

| Historical no-helmet metric | Result |
|---|---|
| Precision | 75 / 95 = 78.9% |
| Recall | 75 / 99 = 75.8% |

At the plotted operating point, 20 no-helmet predictions were false positives and 24 labeled bare heads were missed. These are box counts from a prior run. They cannot establish the deployed checkpoint’s accuracy or the percentage of rider passes detected.

[Confusion matrix](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/runs/detect/train/confusion_matrix.png) · [Training settings](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/runs/detect/train/args.yaml#L1-L13) · [Aggregate metrics](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/runs/detect/train/results.csv#L101) · [README estimates](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/README.md#L417-L433)

### Check the original installation for the missing model

A November log records successful custom model loads on CPU. Look for the trusted file on that machine first. With simulated output, the parser accepted `no_helmet` and `no-helmet` but ignored `No Helmet`. Check the actual class names and verify any numeric ID mapping.

[Class parser](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/helmet_detection.py#L166-L201) · [Accepted aliases](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/helmet_detection.py#L38-L67) · [Excluded weights](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/.gitignore#L76-L81)

### Protect the evidence already in Git

The checkout tracks 97 JPEGs named as face or plate evidence under `data/`, including archived items. Restrict access, move evidence to controlled storage, exclude future captures and review repository history with the owner. No evidence images are reproduced in this audit.

## Why a rider can be missed or misidentified

The system uses three observations to confirm motorcycle motion. It can then act on a single bare-head prediction. It discards earlier head evidence while it waits for motion.

### Three samples take about two seconds at the default rate

At one sample per second, a motorcycle first seen at 0 s gets a second observation at 1 s. It can first qualify at 2 s if motion and a matching bare head are present.

Each main camera submits at most one sample per second. The CPU worker also targets one sample per second across cameras. The gate requires at least three observations spanning 1.5 seconds, consistent travel of 0.6 motorcycle widths and continued movement. Faster sampling alone cannot fix a pass shorter than 1.5 seconds.

[RTSP rate cap](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L172-L176) · [CPU throttle](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L323-L334) · [Motion rules](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L81-L102) · [Decision path](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L346-L416) · [One helmet vote](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L324-L331)

### What the offline replay reproduced

The script injects boxes with 0.90 confidence into the tracking and decision code. “Accepted” means the rules allowed a log request. All writes were mocked.

| Simulated input | Observed decision | Interpretation |
|---|---|---|
| Three bare-head observations, moving bike | Accepted at 2 s | Baseline positive case. |
| Bare head twice, then no head visible | Missed | Neither early result carries forward. |
| Helmet twice, then one bare-head result | Accepted at 2 s | Prior helmet votes do not count. |
| Fixed bare head, bike moves behind it | Accepted at 2 s | No test for shared movement. |
| Helmet throughout or parked motorcycle | No alert | Both negative controls held. |
| One-second pass, sampled at 1 Hz | Missed | Only two samples, including endpoints. |
| Same pass at 5 Hz, six samples | Missed | The 1.5 s minimum still applies. |
| 5 Hz, trial minimum of 0.8 s | Accepted by 1 s | Illustrative tuning only. |
| Five bare-head results on one pass | Accepted once | Deduplication worked in this case. |

### Queue delays also change the decision

Three boxes captured over one second failed at normal speed. The same boxes passed when their simulated processing took two seconds. Motion uses the worker clock, and a full RTSP queue skips incoming frames. Under load, old frames can qualify late and newer riders can be missed.

[Clock and history](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L295-L342) · [Queue handling](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L267-L279) · [Association](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L507-L573) · [Rider tracker](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/rider_tracker.py#L20-L25)

39 targeted tests passed across class mapping, motorcycle filtering, tracking and deduplication. The 13 synthetic cases used simulated timestamps and detector outputs. No camera, model inference or live database was tested.

## How to make the alert dependable

Keep the existing camera workers, dashboard and pending-review workflow. Fix setup first, then use labeled video to separate model errors from tracking and timing errors.

### 01  Make readiness visible

Verify model versions, checksums and labels at startup. If the trained checkpoint is lost, fine-tune a head detector on local helmeted and bare-head examples. Disable alerts for incompatible weights. Expose readiness, last fresh frame and save failures in `/api/health`, which currently returns `ok` without checking either detector. The live detection overlay is off by default. Add a diagnostic view with reasons for each rejection.

[Loading failures](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/helmet_detection.py#L118-L128) · [Health response](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L753-L770) · [Model initialization](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L187-L198) · [Overlay default](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L402-L410)

### 02  Use camera time and keep frames fresh

Carry each frame’s sequence number and monotonic capture time through the queue. Skip duplicates, keep fresh frames and give each camera a turn. Test 3–5 samples per second per main feed. Tune the minimum motion duration and displacement per step together using real traffic. The 0.8 s trial needs field validation.

[Frame source](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/ip_camera_manager.py#L226-L249) · [Frame pairing](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/ip_camera_manager.py#L435-L484) · [Motion checks](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L344-L387)

### 03  Associate each head with the same moving motorcycle

Track each head before checking motion. Link it to a bike using position, size and shared movement. Separate driver and passenger tracks. Test two explicit `no_helmet` votes in three fresh frames, starting at the existing 0.50 threshold. Treat occlusion, conflicting labels and uncertain matches as unknown. A missing helmet box alone is insufficient.

[Head geometry](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L510-L557) · [Current filtering](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L684-L761) · [Tracking order](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L399-L407)

### 04  Save a pending alert before reading the plate

Record capture time, the best head crop and a wider view of the rider and bike. Save a pending row before the potential 10-second plate wait. Attach a plate later only if the match is clear. Require human review before enforcement.

[Plate wait](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/app.py#L515-L579) · [Current crop](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/face_capture.py#L46-L64) · [Insert time](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/database.py#L175-L199)

### Validate on complete rider passes

Use separate tuning and test sessions. Label each rider, bike and helmet state in raw camera clips. Include night, glare, caps, occlusion, pedestrians, cyclists, tricycles, parked bikes and adjacent riders. Compare 512 and 640 input sizes with high-resolution crops above bikes. A 21-pixel head in a 1920-pixel-wide feed shrinks to about 6 pixels at 512.

On held-out clips, measure precision and recall per rider pass, false alerts per camera-hour, duplicates and alert delay. Count misses at detection, association, motion and storage separately.

[Head size filter](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/modules/motorcycle_detector.py#L185-L195) · [Size thresholds](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L120-L137) · [Helmet settings](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/config.py#L173-L189) · [Training size](https://github.com/Codieeee/icapture-system/blob/376e654dbfe83af387ce6451d6636255b8dafabc/backend/runs/detect/train/args.yaml#L9)

### Reproduce the offline checks with Python and NumPy

Run `python check_icapture.py /path/to/icapture-system` from the directory containing the script. It uses a temporary copy of the decision modules, mocks inference and database access, and ignores local environment settings. It leaves the checkout unchanged.
