# License plate recognition

iCapture looks for a plate only after a potential helmet violation involving a rider or passenger. An officer must confirm the number on the saved alert before a simulated owner lookup. The officer must separately inspect and approve a rider photo to verify or issue a citation.

## Windows setup

Use the Python 3.11 environment and dependencies from [HOW_TO_RUN.md](../HOW_TO_RUN.md). Run these commands from the project root. For an existing installation stop the backend and back up its database before upgrading. Preserve the current `.env`, especially the camera key and database settings.

```powershell
.\.venv\Scripts\python.exe backend/setup_models.py --plate-only
.\.venv\Scripts\python.exe backend/setup_plate.py
```

The first command installs only the plate detector and OCR. Omit `--plate-only` for a fresh installation that also needs the public motorcycle and helmet detectors. The second command runs local detector inference and reads an English test line without creating an alert. Both can be run again. No network connection is needed during recognition.

- The [GKES Lab motorcycle plate detector](https://huggingface.co/gkes-lab/motorcycle-license-plate-detection/tree/a1e5640d6cd1e64c2aa2835016dd7f8e6a2e0525) is a single-class YOLOv8n model. The original file is `yolov8_best_plate_detector.pt`. Its pinned SHA-256 is `efbf06004afba6e4be92416ba1c4d79c73da2c0cf2b4b8b87ccc885142b605f7`. The installer checks the hash, class and inference before installing it at `backend/models/plate/best.pt`. Review the model card and [Ultralytics terms](https://www.ultralytics.com/license) for your deployment.
- A working Tesseract with English data is reused. On x64 Windows, the installer can provision [conda-forge Tesseract 5.5.5](https://anaconda.org/conda-forge/tesseract/files) in `local/ocr`. The packages in [ocr-win64.lock](../backend/ocr-win64.lock) are checked by SHA-256. The dashboard finds the executable and `eng.traineddata` without a system PATH change. Other platforms require an existing Tesseract installation with English data.
- The installer stops on a different existing model. For a trusted custom single-class detector, set `PLATE_MODEL_PATH` to its absolute path and run `python backend/setup_plate.py`. Test a candidate outside the application with `--model path/to/candidate.pt`. Load only trusted checkpoints.
- For an offline Windows install, put the original detector, `micromamba-2.10.0-0.tar.bz2` and the original 31 package files listed in the lock file in one folder. The verified folder on the first PC is `local/plate-setup`. Copy it along with the project code to the new machine and run `python backend/setup_models.py --plate-only --from-dir local/plate-setup`. If Tesseract already passes the English check, only the detector is needed. Provision Python dependencies separately. Keep local configuration, officer credentials, backups and evidence private.

### Database and restart

On a fresh database use [schema.sql](../database/schema.sql). On an existing database, use a database account with schema privileges for the upgrade command below. Return to the normal application account when starting iCapture.

```powershell
.\.venv\Scripts\python.exe backend/apply_migration.py
```

The upgrade moves old pending numbers to `plate_suggestion`, clears the previous owner summary and leaves the number editable. It preserves confirmed decisions on subsequent upgrades. Existing issued citations and notification histories keep their plate numbers. The optional simulated registry is separate from this upgrade.

```powershell
.\.venv\Scripts\python.exe backend/app.py
```

Sign in at [the dashboard](http://127.0.0.1:5000/). Check **Plate YOLO** and **Tesseract** in the detector status. The authenticated `GET /api/health` returns their states in `models.plate` and `models.tesseract`. A camera can be offline while both models are ready.

## What an officer sees

| Input | Evidence used |
| --- | --- |
| Paired cameras | The plate camera in the same direction, during the flagged pass. Stale and reassigned streams are rejected. |
| Single camera or a plate camera outage | The original motorcycle area from the main camera, including when the plate feed drops during capture. |
| Dashboard **Footage tests** or **Single Camera** replay | The recorded motorcycle area. |
| **Dual Camera** replay | Samples from the second recording on the shared video timeline. Ambiguous passes remain unassigned. |

The rear camera buffers four samples per second for 15 seconds. For a flagged rider, the search starts at the first qualifying observation on the same camera connection. A sharper rider photo chosen later does not delay that search. Live cameras use the laptop's monotonic clock. Dual replay uses the aligned video times so decoder delays do not change which frames fall inside the search window.

The detector ranks plate regions by confidence and size. OCR checks up to four frames and can straighten a tilted six-character row. Both groups must pass the confidence threshold. Conflicting valid readings leave the suggestion blank.

All dashboard replay and footage results stay in test history. No live incident, owner lookup, citation or notification is created.

The live alert is saved first. Reopen it after capture if the plate has not arrived yet. A single matched crop with uncertain text stays available for manual reading with a blank number. Missing or ambiguous matches leave the rider alert alone. Private test photos can be deleted with the run and expire after seven days. The standalone command-line helmet replay is separate from these dashboard tests.

Compare the crop with the motorcycle. A suggestion uses three digits and three letters, such as `529VXI`. Enter or correct five to eight letters or digits if the evidence supports the number. Spaces and hyphens are removed. Choose **Confirm plate** to save the decision and request a simulated lookup. Correcting a number clears the previous owner summary. An unavailable registry leaves the plate confirmed. Opening an alert alone never runs a lookup. Leave unreadable plates unconfirmed.

## Checks and recovery

For a known, authorized image with one motorcycle plate, run the following command with its actual path and expected number.

```powershell
python backend/setup_plate.py --image path/to/sample.jpg --expected 123ABC
```

The check requires one YOLO crop and an exact OCR match. It performs no database writes. On the first Windows PC, the [Philippine Bureau of Customs illustration on page 28](https://customs.gov.ph/wp-content/uploads/2023/05/2023CMC-60-2023.pdf#page=28) yielded `123ABC`. Controlled camera frames and a synthetic upload used this illustration. The motorcycle and helmet detections in the upload were simulated. The result establishes basic functionality on that sample. Verify real camera alignment and performance with labeled local recordings before relying on suggestions. Record exact matches, missed plates and wrong matches separately.

| Symptom | What to check |
| --- | --- |
| Plate YOLO disabled or unavailable | Check `PLATE_DETECTION_ENABLED`, the file path and model class. Run the local check from the same Python environment. |
| Tesseract unavailable | Check `TESSERACT_CMD` and `TESSDATA_PREFIX`. The latter points to the directory containing `eng.traineddata`. An invalid explicit path must be corrected. |
| No crop | Check the helmet alert, matched motorcycle, direction, camera timing and the detector threshold. Ambiguous scenes are intentionally skipped. |
| Crop and blank number | Check legibility, conflicting frames, OCR confidence and character layout. A manual review can still proceed. |
| Simulated lookup unavailable | Check whether the optional simulated registry was installed. A missing registry does not prevent recognition or plate confirmation. |

The default `PLATE_DETECTION_CONFIDENCE` and `PLATE_OCR_CONFIDENCE` are both 0.50. They control separate decisions. Neither measures field accuracy. To suspend recognition, set both values below in the project `.env` and restart the updated backend. The officer can still confirm plates manually. Keep the upgraded schema and saved evidence.

```dotenv
PLATE_DETECTION_ENABLED=false
PLATE_OPENCV_FALLBACK=false
```
