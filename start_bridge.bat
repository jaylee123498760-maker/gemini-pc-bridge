@echo off
rem PC Bridge - manual start (tray app, no console). A second instance exits by itself.
cd /d "%~dp0"
if exist "%~dp0PCBridge.exe" goto :exe
if not exist "%~dp0.venv\Scripts\pythonw.exe" goto :novenv
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0bridge.py"
goto :ok
:exe
start "" "%~dp0PCBridge.exe"
goto :ok
:novenv
echo [ERROR] .venv not found. Run install.bat first.
pause
exit /b 1
:ok
echo PC Bridge started. Look for the tray icon (hidden icons area).
timeout /t 2 >nul
