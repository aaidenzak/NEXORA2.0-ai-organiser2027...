@echo off
setlocal
cd /d "%~dp0"
title VELORA Personal Intelligence System
color 0B
echo ======================================================
echo              VELORA 2.0 - WINDOWS STARTUP
echo ======================================================
echo.
where py >nul 2>nul
if errorlevel 1 (
  echo ERROR: Python launcher was not found.
  echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/
  echo IMPORTANT: tick "Add Python to PATH" during installation.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  echo [1/3] Creating isolated Python environment...
  py -3 -m venv .venv
  if errorlevel 1 (echo Could not create virtual environment.& pause & exit /b 1)
)
call .venv\Scripts\activate.bat
if errorlevel 1 (echo Could not activate environment.& pause & exit /b 1)
echo [2/3] Installing dependencies. This can take a few minutes...
python -m pip install --upgrade pip --disable-pip-version-check
if errorlevel 1 goto install_error
python -m pip install -r requirements.txt --disable-pip-version-check --retries 5 --timeout 60
if errorlevel 1 goto install_error
if exist .env (
  for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do if not "%%A"=="" set "%%A=%%B"
)
echo.
echo [3/3] Starting VELORA...
echo Open this address: http://127.0.0.1:8000
echo Keep this window open while using VELORA.
echo Press CTRL+C to stop the server.
echo.
python -m uvicorn app:app --host 127.0.0.1 --port 8000
if errorlevel 1 echo VELORA stopped because the server returned an error.
pause
exit /b 0
:install_error
echo.
echo DEPENDENCY INSTALLATION FAILED.
echo The error above is important. Check internet access, then try again.
echo You can also run: .venv\Scripts\python.exe -m pip install -r requirements.txt
pause
exit /b 1
