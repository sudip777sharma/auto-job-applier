@echo off
REM One-command start for Windows: creates the venv on first run, installs requirements, runs checks, starts everything.
cd /d "%~dp0agent-service"
if not exist .venv\Scripts\python.exe (
  py -3.13 -m venv .venv || (echo Python 3.13 not found & exit /b 1)
)
.venv\Scripts\python.exe -m pip install -q -r requirements.lock || exit /b 1
.venv\Scripts\python.exe -m app.launcher %*
