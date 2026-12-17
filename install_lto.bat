@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Set up the project environment first. See HOW_TO_RUN.md.
    exit /b 1
)
".venv\Scripts\python.exe" -B -X utf8 backend\install_lto.py
exit /b %errorlevel%
