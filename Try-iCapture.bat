@echo off
setlocal
cd /d "%~dp0"
echo iCapture - Choose a video. First setup downloads Python packages and model files.
set "check=import sys; sys.exit(0 if sys.version_info[:2]==(3,11) and sys.maxsize>2**32 else 1)"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -I -B -c "%check%" >nul 2>&1
    if errorlevel 1 goto broken
    ".venv\Scripts\python.exe" -B -X utf8 try_video.py %*
    goto finish
)
py -3.11 -I -B -c "%check%" >nul 2>&1
if not errorlevel 1 (
    py -3.11 -B -X utf8 try_video.py %*
    goto finish
)
python -I -B -c "%check%" >nul 2>&1
if errorlevel 1 goto missing
python -B -X utf8 try_video.py %*
:finish
set "result=%errorlevel%"
if not "%result%"=="0" echo Check the error above and HOW_TO_RUN.md.
goto end
:broken
echo The project environment cannot run 64-bit Python 3.11. Check its base interpreter before repairing it.
goto failed
:missing
echo Install 64-bit Python 3.11 and see HOW_TO_RUN.md.
:failed
set "result=1"
:end
if "%~1"=="" pause
exit /b %result%
