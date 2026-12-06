@echo off
setlocal
echo === Remote PC Control: Outside Access Setup (Tailscale) ===
echo.

where tailscale >nul 2>&1
if errorlevel 1 (
    if not exist "C:\Program Files\Tailscale\tailscale.exe" (
        echo Tailscale is not installed yet.
        echo Attempting install via winget...
        winget install --id Tailscale.Tailscale -e --accept-source-agreements --accept-package-agreements
        if errorlevel 1 (
            echo.
            echo Could not auto-install Tailscale. Download manually from:
            echo   https://tailscale.com/download/windows
            pause
            exit /b 1
        )
    )
)

echo.
echo Checking Tailscale status...
tailscale status
echo.
echo Next steps for 4G / Outside-Home access on iPhone:
echo   1. Sign in to the same Tailscale account on this PC and on your iPhone Tailscale app.
echo   2. Open Remote PC Control -^> Power tab -^> Outside Access (M4) to scan the Tailscale QR code.
echo   3. Make sure your PIN in config.json is NOT the default "1234"!
pause
