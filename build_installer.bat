@echo off
rem PC Bridge - rebuild dist\PCBridge\PCBridge.exe and dist\PC-Bridge-Setup.exe in one step
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" goto :novenv
"%~dp0.venv\Scripts\python.exe" "%~dp0build.py" %*
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
:novenv
echo [ERROR] .venv not found. Run install.bat first (it creates the virtual environment).
pause
exit /b 1
