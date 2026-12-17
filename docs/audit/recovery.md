# Storage, backup and restart

These steps apply to the [17 December audit](implicit-machine-state.md). Existing database rows, camera registrations, evidence, keys and policy settings stay in place during the code update. This installation needs no schema migration.

## Before the first restart

1. Keep `.artifacts/mariadb/data`, `.artifacts/python`, `.venv`, `.env`, `data`, `local` and the model files. The running MariaDB instance uses port 3307 on this machine. Its configuration is in `.artifacts/mariadb/data/my.ini`. The Python environment also depends on a junction under `.artifacts/python`. Exclude the installation from blanket cleanup, especially `git clean -x`. New disposable OCR downloads use `.cache/ocr-setup`.
2. Let active footage tests and live writes finish. Stop the previous dashboard gracefully in its console. Keep MariaDB running. An older server cannot participate in the new ownership protocol.
3. From the project root run `.\Backup-iCapture.ps1`. A matching local dump tool must be on PATH or at the XAMPP location. Use `-DumpTool` with the full executable path to select another installation. The script uses the local database configured in `.env` and refuses conflicting process overrides. It never stops services, imports a dump or changes application records.
4. Start the dashboard with `.\.venv\Scripts\python.exe -B backend\app.py`. Use the full entry point so it acquires ownership. The process reserves the HTTP port, locks the runtime directory and acquires a database session lock before recovery or capture. Database connection loss releases the MySQL lock. A monitor checks ownership and storage every two seconds and stops the process on loss.
5. On first adoption, the server checks existing evidence paths and footage history. It adds an installation identifier to `storage_settings` and matching `.icapture-root` markers in runtime, evidence, legacy, archive, footage and pending-review directories. Keep the markers with the corresponding backup. If a check fails, stop and verify the database, volume and directories. Creating empty replacements or copying individual markers can mask a mismatch.
6. Sign in again and open **Storage → Inspect Storage**. Resolve any missing or unreferenced files from the same recovery set before running manual maintenance. Inspect leaves files, review slots, statuses and audit records unchanged. Automatic archive and cleanup follow their switches and respect both hold flags. Emergency mode increases the batch size only. Manual archive or cleanup explicitly requests that operation. Switch archives only when there are no archived records and the destination is an existing dedicated empty directory or an archive already paired to this installation.

## What the backup contains

The Windows script creates a new user-restricted directory under `%LOCALAPPDATA%\iCapture\Recovery`. A completed set has `verified.json`. A partial manifest indicates an incomplete backup. The script checks the InnoDB table contents, files and directory list before and after the copy. It rejects an occupied footage slot. For a consistent capture, keep all writers stopped. A separate restore test is still necessary.

- `database.sql` contains a logical single-transaction dump with binary data in hex. Use a fresh, isolated database for restoration. Never copy the running MariaDB data directory as a backup.
- `data` includes private footage, selections, live and legacy evidence, archive, quarantine, pending jobs and persistent administrator state when present. The script preserves empty directories. An external archive is copied under `custom-archive`. Local review exports and the default replay clip are included when present.
- `env.dpapi` and the optional `my.ini.dpapi` use Windows protection for the current user. The SQL dump, source, runtime files and images remain readable to the backup owner. Store an encrypted copy on an independent device and protect recovery keys separately. A local backup alone cannot recover a lost computer or Windows account.
- `source.zip` contains working project sources including unstaged modules. `runtime.zip` contains available project models, exported models, local relay, OCR installation and the project-managed base Python interpreter when present. The manifest records Python and installed package versions. Recreate the venv at its destination. Compiled caches, system drivers, external model paths, server binaries and package wheels need separate provisioning.

## Restore rehearsal

1. Work in a private staging directory with the dashboard stopped. Check each relative path and SHA-256 in `verified.json` and the directory list. Inspect both ZIP archives before extracting them. A set taken before the update can lack the source and runtime ZIPs.
2. Recover protected settings under the same Windows account. In PowerShell, use the following only in the protected backup directory. It creates a separate preview file and refuses to overwrite an existing file. Keep plaintext private.

```powershell
Add-Type -AssemblyName System.Security
$encrypted = [IO.File]::ReadAllBytes((Resolve-Path -LiteralPath .\env.dpapi).Path)
$bytes = [System.Security.Cryptography.ProtectedData]::Unprotect(
    $encrypted, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
$preview = [IO.File]::Open((Join-Path $PWD 'env.recovered'), 'CreateNew')
try { $preview.Write($bytes, 0, $bytes.Length) } finally { $preview.Dispose() }
```

3. Review server paths and ports before using a recovered configuration. Import `database.sql` into an **empty test schema on a separate local instance**. Point only the staged app at that instance. Compare all table counts and hashes, including secondary photo BLOBs. The hash calculation is in [database_state](../../backend/backup_state.py).
4. Restore the matching media, private state, empty folders and markers. Keep any custom archive isolated from the original. The staged app must never point at the production archive or camera feeds. Disable camera registrations only in the disposable copy for a rehearsal. Check every evidence reference and footage result before enabling background work. Keep a separate untouched backup because normal startup resumes retention.
5. After deployment verify the configured model hashes and actual devices in authenticated `/api/health`. Confirm fresh decodes and completed analyses for each enabled main camera. An active process with zero frames provides no monitoring coverage. Use **Replay Test** for synthetic streams. The legacy localhost publisher at port 8554 and path `/test` stays registered but cannot join live processing.

## Recovery behavior

- Accepted reviews are written to `data/pending-reviews` before entering the logging queue. A retry can reuse a byte-identical JPEG. A conflicting file stays untouched. The event, additional photos and camera total commit together. Interrupted jobs retry on startup and while processing. An unresolved job remains on disk and appears in health warnings. Optional OCR does not reopen retired camera windows.
- Password changes survive restart in `data/runtime/admin.json` and retire other signed sessions. The configured session lifetime is one hour. The browser checks the saved incident code before trusting a viewed ID. This handles restores that discard or reuse numeric IDs.
- CLI reports include the requested sampling rate, sample times, model digests, execution devices, fallback counters and settings. Completed dashboard tests keep the run summary in `progress.runtime` and timestamps in `samples.jsonl` alongside the review. These follow the existing seven-day test retention. Live run summaries keep the latest 64 sample times and per-run queue drops. Compare a fixed recording at the same sampling rate after a cold start, warm reuse and accelerator failure.
- Run `python -m pytest -q` in an isolated checkout with a disposable database target. The two loopback integration tests require the relay. Run `node backend/tests/reader_state.cjs` to exercise independent browsers and a restored ID sequence.
