@echo off
rem Stream Scoop launcher for Windows. Double-click it. Sets everything up the first time.
rem Any arguments are passed on:  run.bat LINK --audio mp3
setlocal
title Stream Scoop
set "VENV_PY=%~dp0.venv\Scripts\python.exe"

if exist "%VENV_PY%" goto packages

set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo Stream Scoop needs Python 3.11 or newer: https://www.python.org/downloads/
    echo Tick "Add python.exe to PATH" when installing.
    goto failed
)
echo First run, setting things up...
%PY% -m venv "%~dp0.venv" || goto failed

:packages
rem Checks the packages themselves, so a failed install is simply retried next time.
"%VENV_PY%" -c "import yt_dlp, rich, readchar, websockets" >nul 2>&1 && goto launch
echo Installing packages...
"%VENV_PY%" -m pip install --quiet --disable-pip-version-check -r "%~dp0requirements.txt" || goto failed

:launch
"%VENV_PY%" "%~dp0main.py" %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
pause
exit /b 1
