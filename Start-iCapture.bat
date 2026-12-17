@echo off
setlocal
cd /d "%~dp0" || exit /b 1
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-iCapture.ps1" %*
set "result=%errorlevel%"
if not "%result%"=="0" echo See HOW_TO_RUN.md for troubleshooting. Existing installations use the manual start steps.
if "%~1"=="" pause
exit /b %result%
