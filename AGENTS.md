# Working on iCapture

This is the Odiongan BSIT capstone. A fixed roadside camera and local models find possible helmet violations for a human reviewer. The plate reader, second camera and LTO simulation are optional. No field accuracy has been established. Keep live evidence separate from test runs.

## Start in the repository root

- Read [HANDOFF.md](HANDOFF.md) for current behavior and open work, then [HOW_TO_RUN.md](HOW_TO_RUN.md) for commands. Check `git status -sb` and preserve the owner's changes. The audit, performance reports and design plan describe specific past builds. The source and tests take precedence.
- When asked to set up a **fresh Windows x64 clone**, run `.\Start-iCapture.bat -SetupOnly` from PowerShell. This creates a local Python 3.11 environment, verified public models, private MariaDB and fresh credentials. It needs internet and several GB of free space. Let the downloads finish. Rerun after fixing a failed download. Use `-CoreOnly` to defer the optional OCR and RTSP replay packages and disclose the resulting limitations.
- When asked to run the dashboard on that installation, use `.\Start-iCapture.bat` in the foreground or `.\Start-iCapture.bat -NoBrowser` for a headless check. Default URL is [localhost](http://127.0.0.1:5000/). Keep that process alive for the operator. Ctrl+C stops the workers and its private database. Point the operator to the local `.env` for the initial login. Never paste credentials into chat or logs.
- A manual installation has its own database, `.env` and keys. Check for `local/instance/root.key` before choosing the portable launcher. On the original Windows host `.artifacts/mariadb` and `.artifacts/python` are essential. Follow [recovery](docs/audit/recovery.md) and use `.\.venv\Scripts\python.exe -B backend\app.py` with that database already running. Never start another processing owner on an existing installation.
- A Git clone starts with **zero cameras and records**. No old chat, video, trained custom weights or credentials are needed. For the first hardware trial use **Footage tests** with an authorized recording. Register an authorized camera only when asked. A healthy DB and ready models can coexist with `detection.state=waiting` until the first camera supplies frames.

## Where to change things

| Area | Code |
| --- | --- |
| Install and settings | `Start-iCapture.ps1`, `backend/windows_dashboard.py`, `.env.example`, `backend/config.py`, `setup_models.py`, `setup_plate.py` |
| Web app | `backend/app.py` serves Flask and `frontend/` directly. Routes live in `backend/routes/`. There is no frontend build step. |
| Capture and preview | `backend/modules/ip_camera_manager.py`, `frame_sync.py`, `display_tracker.py`. Preview tracking cannot authorize evidence. |
| Inference and review | `frame_analysis.py`, `rider_pipeline.py`, `rider_tracker.py`, `photo_selection.py`, `review_journal.py`, `citation_photos.py`. Preserve per-rider identity and measured photos. |
| Test modes | `try_video.py` and `backend/replay.py` are database-free. `footage.py`, `footage_player.py`, `live_replay.py` and `replay_plates.py` keep dashboard tests separate. |
| Persistence | `database/schema.sql` is for a new instance. Upgrade logic lives in `backend/apply_migration.py`. Review `modules/installation.py`, `evidence_manager.py` and `maintenance.py` together. |

## Checks

Use the project interpreter, even if the system Python is newer. In a separate PowerShell session in a development clone with no real records, run

```powershell
$env:DB_HOST = '127.0.0.1'
$env:DB_PORT = '1'
.\.venv\Scripts\python.exe -B -m pytest -q -ra
node backend/tests/reader_state.cjs
Get-ChildItem frontend/js/*.js | ForEach-Object { node --check $_.FullName }
```

Close that shell before launching the dashboard. The suite uses synthetic fixtures. Two integration tests require MediaMTX and skip without it. Node is only for JS checks. See [the handoff](HANDOFF.md) for browser and performance checks. Run relevant tests after changes and report any skips or unavailable hardware.

## Boundaries to preserve

- Never commit `.env`, keys, `data/`, `local/`, `.artifacts/`, model binaries, clips, screenshots, builds or dumps. Avoid `git clean -x`, blanket resets and copying old virtual environments. An ignored folder can contain the only live database.
- Keep database, storage markers, media, pending jobs and camera key together. Never bypass the ownership check, run fresh schema SQL against existing records, or use a real camera or live database as a test fixture.
- Keep processing local by default. A review candidate is a lead. Keep authentication, CSRF, officer confirmation, photo approval and ambiguous-plate suppression intact. LTO lookups and notifications are simulations.
- Start with CPU settings. Measure completed inference, frame age, drops and actual devices on the new laptop before changing backends, thresholds or FPS. Keep benchmark outputs private under `local/`.
