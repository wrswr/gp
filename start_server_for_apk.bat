@echo off
setlocal
cd /d "%~dp0"

echo Starting Lumo Trade for a trusted local network...
echo This exposes TCP 7070 on the computer's network interfaces.
echo Do not enable router port forwarding or expose this port to the Internet.
set "LUMO_BIND_ADDRESS=0.0.0.0"
docker compose up -d
if errorlevel 1 (
  echo.
  echo Failed to start. Make sure Docker Desktop is running.
  pause
  exit /b 1
)

echo.
echo Find the computer's Wi-Fi IPv4 address with: ipconfig
echo Enter that address with port 7070 in the Lumo Trade Android app.
echo Example: 192.168.1.20:7070
pause
