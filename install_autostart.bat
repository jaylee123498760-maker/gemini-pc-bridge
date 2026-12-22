@echo off
cd /d "%~dp0"
if exist "%~dp0PCBridge.exe" ("%~dp0PCBridge.exe" --autostart on) else ("%~dp0.venv\Scripts\python.exe" "%~dp0bridge.py" --autostart on)
echo Autostart registered (HKCU Run: PCBridge).
pause
