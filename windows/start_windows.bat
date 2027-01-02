@echo off
setlocal
cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
    echo [ERR] Virtual environment not found. Run windows\install_windows.bat first.
    exit /b 1
)

set "PY=.venv\Scripts\python.exe"
if not defined PORT_BRAIN set PORT_BRAIN=8790
if not defined SKYDIVE_STARTUP_TIMEOUT set SKYDIVE_STARTUP_TIMEOUT=90

set "BRAIN_ARGS="
"%PY%" windows\brain_health.py --port %PORT_BRAIN%
if errorlevel 1 (
    echo [MiniSkydive] Starting MiniSkydive Brain on http://127.0.0.1:%PORT_BRAIN% ...
    if not exist "runs" mkdir "runs"
    start "MiniSkydive-Brain" /min cmd /c ""%PY%" -m skydive_agent.cli serve --config config.toml --target windows --live --host 127.0.0.1 --port %PORT_BRAIN% >> "runs\brain.log" 2>&1"
    echo [MiniSkydive] Waiting for the brain to become ready ^(up to %SKYDIVE_STARTUP_TIMEOUT%s^)...
    "%PY%" windows\brain_health.py --port %PORT_BRAIN% --wait %SKYDIVE_STARTUP_TIMEOUT%
    if errorlevel 1 (
        echo [ERROR] MiniSkydive brain failed to start on 127.0.0.1:%PORT_BRAIN%. Recent log:
        powershell -NoProfile -Command "Get-Content -Path 'runs\brain.log' -Tail 25 -ErrorAction SilentlyContinue"
        goto :brain_failed
    )
    set "BRAIN_ARGS=--owns-backend"
) else (
    echo [MiniSkydive] Reusing the MiniSkydive Brain already running on http://127.0.0.1:%PORT_BRAIN%
)

echo [MiniSkydive] Launching MiniSkydive Windows Floating Companion...
"%PY%" windows\miniskydive_win.py --url ws://127.0.0.1:%PORT_BRAIN%/v1/session %BRAIN_ARGS%
exit /b %ERRORLEVEL%

:brain_failed
exit /b 1
