@echo off
rem PC Bridge - regenerate SKILL.md for the CURRENT folder path (run after moving the folder)
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%~dp0PCBridge.exe" goto :exe
if not exist "%PY%" goto :novenv
"%PY%" "%~dp0bridge.py" --gen-skill
"%PY%" "%~dp0bridge.py" --autostart status
goto :done
:exe
"%~dp0PCBridge.exe" --gen-skill
goto :done
:novenv
echo [ERROR] .venv not found. Run install.bat first.
pause
exit /b 1
:done
echo.
echo SKILL.md generated: %~dp0SKILL.md
echo Attach this folder to Gemini and paste SKILL.md into the chat / Gem instructions.
pause
