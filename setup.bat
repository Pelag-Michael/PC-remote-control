@echo off
setlocal
cd /d "%~dp0"

set "LOCAL_DIR=%LOCALAPPDATA%\RemotePCControl"
set "VENV_DIR=%LOCAL_DIR%\.venv"
set "PY_PATH_FILE=%LOCAL_DIR%\python_path.txt"
set "PY_EXE="
set "TARGET_PY="

echo [1/3] Checking Python 3.10+...
call :find_python
if not defined PY_EXE (
    echo ERROR: Python 3.10+ not found. Install Python 3.10+ from python.org and tick "Add python.exe to PATH".
    if /i not "%~1"=="--no-pause" pause
    exit /b 1
)
echo Using Python: %PY_EXE%
"%PY_EXE%" --version

if not exist "%LOCAL_DIR%" mkdir "%LOCAL_DIR%"

"%PY_EXE%" -m venv --help >nul 2>&1
if errorlevel 1 (
    echo [2/3] Python 'venv' module not available ^(embeddable Python^). Using "%PY_EXE%" directly...
    echo %PY_EXE%> "%PY_PATH_FILE%"
    set "TARGET_PY=%PY_EXE%"
) else (
    if exist "%PY_PATH_FILE%" del /f /q "%PY_PATH_FILE%" >nul 2>&1
    if not exist "%VENV_DIR%\Scripts\python.exe" (
        echo [2/3] Creating virtual environment at "%VENV_DIR%"...
        "%PY_EXE%" -m venv "%VENV_DIR%"
        if errorlevel 1 (
            echo ERROR: Failed to create virtual environment at "%VENV_DIR%".
            if /i not "%~1"=="--no-pause" pause
            exit /b 1
        )
    ) else (
        "%VENV_DIR%\Scripts\python.exe" -c "import sys" >nul 2>&1
        if errorlevel 1 (
            echo [2/3] Recreating broken virtual environment...
            rmdir /s /q "%VENV_DIR%"
            "%PY_EXE%" -m venv "%VENV_DIR%"
            if errorlevel 1 (
                echo ERROR: Failed to recreate virtual environment at "%VENV_DIR%".
                if /i not "%~1"=="--no-pause" pause
                exit /b 1
            )
        ) else (
            echo [2/3] Using existing virtual environment at "%VENV_DIR%"...
        )
    )
    set "TARGET_PY=%VENV_DIR%\Scripts\python.exe"
)

echo [3/3] Installing dependencies...
if /i "%TARGET_PY%"=="%VENV_DIR%\Scripts\python.exe" (
    "%TARGET_PY%" -m pip install --upgrade pip
)
"%TARGET_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies from requirements.txt.
    if /i not "%~1"=="--no-pause" pause
    exit /b 1
)

echo.
if /i "%TARGET_PY%"=="%VENV_DIR%\Scripts\python.exe" (
    echo Setup complete! ^(venv stored locally at %VENV_DIR%^)
) else (
    echo Setup complete! ^(using Python at %TARGET_PY%^)
)
echo Next:
echo   1. Edit config.json if you want to change PIN (default: 1234) or port (default: 38417).
echo   2. Right-click allow_firewall.bat -^> Run as administrator (once).
echo   3. Run install_start_menu.bat and/or install_startup.bat.
if /i not "%~1"=="--no-pause" pause
exit /b 0

:find_python
for /f "delims=" %%P in ('where python 2^>nul') do (
    echo "%%P" | find /i "\WindowsApps\" >nul
    if errorlevel 1 (
        call :try_python "%%P"
        if defined PY_EXE goto :eof
    )
)
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    call :try_python "%%P"
    if defined PY_EXE goto :eof
)
for %%V in (314 313 312 311 310) do (
    call :try_python "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
    if defined PY_EXE goto :eof
    call :try_python "%ProgramFiles%\Python%%V\python.exe"
    if defined PY_EXE goto :eof
    call :try_python "C:\Python%%V\python.exe"
    if defined PY_EXE goto :eof
)
goto :eof

:try_python
if not exist "%~1" goto :eof
"%~1" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_EXE=%~1"
goto :eof
