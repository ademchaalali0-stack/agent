@echo off
rem One-time setup: creates a virtual environment and installs the packages.
cd /d "%~dp0"
python -m venv .venv
if errorlevel 1 (
  echo Python is not installed or not in PATH. Install it from https://www.python.org/downloads/ and tick "Add Python to PATH".
  pause
  exit /b 1
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
if not exist .env copy .env.example .env
echo.
echo Done. Now open the .env file and paste your ANTHROPIC_API_KEY, then double-click run.bat
notepad .env
pause
