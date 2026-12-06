@echo off
netsh advfirewall firewall delete rule name="Remote PC Control 8765" >nul 2>&1
netsh advfirewall firewall delete rule name="Remote PC Control 38417" >nul 2>&1
netsh advfirewall firewall add rule name="Remote PC Control 38417" dir=in action=allow protocol=TCP localport=38417
if errorlevel 1 (
    echo.
    echo ERROR: Please right-click allow_firewall.bat and choose "Run as administrator".
) else (
    echo.
    echo Firewall rule added for TCP port 38417!
)
pause
