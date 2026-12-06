@echo off
setlocal
cd /d "%~dp0"

set "START_MENU=%APPDATA%\Microsoft\Windows\Start Menu\Programs"
set "SHORTCUT=%START_MENU%\Remote PC Control.lnk"
set "TARGET=%SystemRoot%\System32\wscript.exe"
set "VBS=%~dp0launch_dashboard.vbs"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$sc = $ws.CreateShortcut('%SHORTCUT%'); " ^
  "$sc.TargetPath = '%TARGET%'; " ^
  "$sc.Arguments = '\"%VBS%\"'; " ^
  "$sc.WorkingDirectory = '%~dp0'; " ^
  "$sc.Description = 'Open Remote PC Control & iPhone Link'; " ^
  "$sc.IconLocation = '%SystemRoot%\System32\SndVol.exe,0'; " ^
  "$sc.Save()"

if errorlevel 1 (
    echo Failed to create Start Menu shortcut.
    pause
    exit /b 1
)

echo Created Start Menu shortcut:
echo %SHORTCUT%
echo.
echo Press Windows key and type "Remote PC Control" to launch anytime!
pause
