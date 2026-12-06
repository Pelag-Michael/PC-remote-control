@echo off
setlocal
cd /d "%~dp0"

set "LOCAL_DIR=%LOCALAPPDATA%\RemotePCControl"
set "PY=%LOCAL_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" if exist "%LOCAL_DIR%\python_path.txt" (
    set /p PY=<"%LOCAL_DIR%\python_path.txt"
)
if not exist "%PY%" set "PY=%~dp0.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo Python environment not found. Please run setup.bat first.
    pause
    exit /b 1
)

"%PY%" app.py
pause
