# Run iCapture

Run commands from the project root, the folder containing `backend` and `frontend`. Use 64-bit Python 3.11. The dashboard uses MySQL.

## Quick laptop test

Extract the ZIP first. Use a writable location such as a folder under Documents. Keep your footage outside the repository or in the ignored `local/` folder. Choose a short constant-frame-rate video for the first test.

- **Windows** — Install Python 3.11 with the Python launcher and Tcl/Tk. Double-click `Try-iCapture.bat`. Alternatively, in PowerShell run `py -3.11 try_video.py "C:\Videos\road.mp4"`.
- **Linux or macOS** — Run `python3.11 try_video.py "/path/to/road.mp4"`. The file picker needs Tk. Pass a path if Tk is unavailable.

Selecting a clip starts setup. The launcher uses installed dependencies if they match, otherwise it creates or reuses the project's `.venv` and installs the pinned requirements there. It downloads missing [public weights](docs/HELMET_SETUP.md) and checks the downloads. Use the manual setup below for custom models or an offline installation. Local replay needs no login, API key, MySQL, webcam or plate camera.

The terminal prints progress. Inference can take longer than the video itself. When the review opens, press Play. Blue marks motorcycles, yellow indicates pending checks, green indicates a helmet prediction and red marks a rider flagged for review. The silent MP4 shows only the analyzed samples, normally four per second. The printed timestamps refer to the original clip. A failed detector stops the run. A successful run with zero alerts can still contain missed riders.

Each successful run gets its own folder in `local/reviews/`. Open `index.html` again to replay it. If your browser blocks local files, open `review.mp4` in a media player and inspect the `alert-*.jpg` images and `report.json` directly. Add `--no-open` to save without launching a browser. No dashboard entries are created. Delete review folders when you no longer need them.

If setup stops, check that you have 64-bit Python 3.11, free disk space and internet access for setup. On Windows, check `py -3.11 --version`. On Linux, install the Python venv package if your distribution supplies it separately. If a download fails, rerun the launcher after reconnecting. The manual commands below help isolate installation problems.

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

Review [model sources and terms](docs/HELMET_SETUP.md). To use the optional public helmet detector together with the motorcycle detector, run

```sh
python backend/setup_models.py
```

If you have a trusted compatible `backend/models/yolov5/best.pt`, use `python backend/setup_models.py --motorcycle-only`. Startup does not download missing weights.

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

Set a private `ADMIN_PASSWORD` for the dashboard. The administrator username defaults to `admin`. The login uses these environment settings. Password changes made from the running dashboard last only until a restart.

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

For an existing iCapture database, back it up, stop the app, check `.env` and run only the upgrade command. It adds missing columns, indexes and storage settings. The LTO demo is optional. The upgrade only changes demo contact data when explicitly run with `--include-simulation` against an installed LTO simulation.

```sh
python backend/apply_migration.py
```

## 5. Start monitoring

```sh
python backend/app.py
```

1. Open [the local dashboard](http://127.0.0.1:5000/) and sign in using the credentials from step 3.
2. Under **Cameras**, select **Add Camera Pair**. Fill in the location and direction. Use the main camera's private IP address, RTSP port and stream path. Enter the path separately from the host and credentials.
3. Keep **Active** checked. Leave **Include a plate camera for OCR** unchecked for a single camera. Save and open the dashboard.
4. Check the detection status and analyzed frames per second. Wait for the camera to receive fresh frames. Check **Pending** events for both the rider and motorcycle in the same image. Leave the plate blank when it cannot be verified.
5. Press Ctrl+C in the terminal to stop the server.

For startup problems, check the terminal and `GET /api/health`. The authenticated response includes recent feed timings and decision reasons. See [field checks](docs/HELMET_SETUP.md) before drawing any accuracy conclusions.

Run the automated tests with `python -m pytest -q`. They require neither a live camera nor MySQL.
