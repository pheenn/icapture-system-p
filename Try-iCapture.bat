@echo off
setlocal
cd /d "%~dp0"
echo iCapture - Choose a video. First setup downloads Python packages and model files.
where py >nul 2>nul
if errorlevel 1 (
    python -X utf8 try_video.py
) else (
    py -3.11 -X utf8 try_video.py
)
set "result=%errorlevel%"
if not "%result%"=="0" echo Check that 64-bit Python 3.11 is installed and see HOW_TO_RUN.md.
pause
exit /b %result%
