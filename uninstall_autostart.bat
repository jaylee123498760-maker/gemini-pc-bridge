@echo off
cd /d "%~dp0"
if exist "%~dp0PCBridge.exe" ("%~dp0PCBridge.exe" --autostart off) else ("%~dp0.venv\Scripts\python.exe" "%~dp0bridge.py" --autostart off)
echo Autostart removed. The running bridge keeps running (tray icon - Exit to stop it).
pause
