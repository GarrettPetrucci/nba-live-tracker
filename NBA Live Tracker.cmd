@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto check
where py >nul 2>&1
if errorlevel 1 goto fallback
py -3 -m venv .venv
if errorlevel 1 goto failed
goto install

:fallback
python -m venv .venv
if errorlevel 1 goto failed

:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed

goto launch

:check
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, httpx, tzdata" >nul 2>&1
if errorlevel 1 goto install

:launch
".venv\Scripts\python.exe" app.py --open %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo NBA Live Tracker could not start. Check the error above and verify Python 3.11 or newer is installed.
pause
exit /b 1
