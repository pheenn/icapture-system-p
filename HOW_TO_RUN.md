# Run iCapture

Run commands from the project root, the folder containing `backend` and `frontend`. Use 64-bit Python 3.11. The dashboard uses MySQL. For video replay alone, complete steps 1 and 2.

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

The JSON report gives candidate times in seconds from the start of the clip. The command uses local models and does not create violation records or save images. For a slow machine, this is the simplest way to check a clip at its original timing.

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
