@echo off
rem ======================================================================
rem  PC Bridge - one-click SOURCE install (no Python needed)
rem   1) get uv (downloads a local copy into .uv\ if not installed)
rem   2) uv-managed standalone Python 3.12 + .venv
rem   3) install packages   4) generate SKILL.md for this folder
rem   5) register autostart  6) start the tray app
rem  Options:  install.bat /noautostart   install.bat /norun
rem ======================================================================
setlocal
cd /d "%~dp0"
set "HERE=%~dp0"
set "PCB_HERE=%~dp0"
set "AUTOSTART=1"
set "RUN=1"
for %%A in (%*) do (
  if /I "%%~A"=="/noautostart" set "AUTOSTART=0"
  if /I "%%~A"=="/norun" set "RUN=0"
)
set "UV_PYTHON_INSTALL_DIR=%HERE%.uv\python"
set "UV_NO_MODIFY_PATH=1"
echo.
echo ==== PC Bridge install : %HERE% ====
echo.

rem ---------- 1) uv
set "UV="
if exist "%HERE%.uv\uv.exe" set "UV=%HERE%.uv\uv.exe"
if defined UV goto :have_uv
where uv >nul 2>nul
if not errorlevel 1 set "UV=uv"
if defined UV goto :have_uv
echo [1/6] Downloading uv (Python package manager) ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol='Tls12'; $z=Join-Path $env:TEMP 'pcbridge-uv.zip'; Invoke-WebRequest 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' -OutFile $z -UseBasicParsing; Expand-Archive -LiteralPath $z -DestinationPath (Join-Path $env:PCB_HERE '.uv') -Force; Remove-Item $z"
if errorlevel 1 goto :fail
set "UV=%HERE%.uv\uv.exe"
if not exist "%UV%" goto :fail
:have_uv
echo [1/6] uv: %UV%

rem ---------- 2) Python + venv
if exist "%HERE%.venv\Scripts\python.exe" goto :have_venv
echo [2/6] Creating standalone Python 3.12 + .venv (first time: ~1 min) ...
"%UV%" venv "%HERE%.venv" --python 3.12 --python-preference only-managed
if errorlevel 1 goto :fail
goto :venv_done
:have_venv
echo [2/6] Reusing existing .venv
:venv_done
set "PY=%HERE%.venv\Scripts\python.exe"

rem ---------- 3) packages
echo [3/6] Installing packages ...
"%UV%" pip install --python "%PY%" -r "%HERE%requirements.txt"
if errorlevel 1 goto :fail

rem ---------- stop a running bridge (upgrade)
"%PY%" "%HERE%bridge.py" --stop >nul 2>nul

rem ---------- 4) SKILL.md
echo [4/6] Generating SKILL.md for this folder ...
"%PY%" "%HERE%bridge.py" --gen-skill
if errorlevel 1 goto :fail

rem ---------- 5) autostart
if "%AUTOSTART%"=="1" (
  echo [5/6] Registering autostart at Windows logon ...
  "%PY%" "%HERE%bridge.py" --autostart on >nul
) else (
  echo [5/6] Autostart skipped
)

rem ---------- 6) run
if "%RUN%"=="1" (
  echo [6/6] Starting PC Bridge tray app ...
  start "" "%HERE%.venv\Scripts\pythonw.exe" "%HERE%bridge.py"
) else (
  echo [6/6] Start skipped
)
echo.
echo ==== Done ====
echo  - Folder to attach to Gemini : %HERE%
echo  - Paste this into Gemini     : %HERE%SKILL.md
echo  - Settings                   : tray icon - right click - Settings
echo.
if not "%PCB_NOPAUSE%"=="1" pause
exit /b 0

:fail
echo.
echo [ERROR] Install failed. See messages above.
if not "%PCB_NOPAUSE%"=="1" pause
exit /b 1
