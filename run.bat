@echo off
rem Starts the agent. Add --auto after agent.py to stop it asking for approval.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python agent.py %*
pause
