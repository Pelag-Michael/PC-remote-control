@echo off
cd /d "%~dp0"

set "LOCAL_DIR=%LOCALAPPDATA%\RemotePCControl"
set "PY=%LOCAL_DIR%\.venv\Scripts\python.exe"
set "PYW=%LOCAL_DIR%\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" if exist "%LOCAL_DIR%\python_path.txt" (
    set /p PY=<"%LOCAL_DIR%\python_path.txt"
)
if not exist "%PYW%" if exist "%PY%" (
    for %%I in ("%PY%") do set "PYW=%%~dpIpythonw.exe"
)
if not exist "%PYW%" (
    set "PY=%~dp0.venv\Scripts\python.exe"
    set "PYW=%~dp0.venv\Scripts\pythonw.exe"
)

if not exist "%PYW%" (
    echo Python environment not found! Please run setup.bat first on this PC.
    if /i not "%~1"=="--no-pause" pause
    exit /b 1
)

"%PY%" -c "import fastapi, uvicorn, segno, psutil, pycaw, PIL, winpty, screen_brightness_control" >nul 2>&1
if errorlevel 1 (
    echo Python environment is invalid or missing dependencies. Please run setup.bat first.
    if /i not "%~1"=="--no-pause" pause
    exit /b 1
)

set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "LAUNCHER=%STARTUP_DIR%\RemotePCControl.vbs"

echo Creating startup launcher at:
echo %LAUNCHER%

(
  echo Set shell = CreateObject("WScript.Shell"^)
  echo shell.CurrentDirectory = "%~dp0"
  echo shell.Run """%PYW%"" ""%~dp0app.py""", 0, False
) > "%LAUNCHER%"

echo.
echo Done! Remote PC Control will now start silently when Windows logs in.
echo Starting it in background right now...
wscript "%LAUNCHER%"
if /i not "%~1"=="--no-pause" pause
