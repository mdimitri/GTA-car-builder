@echo off
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo The Python environment is missing. Run setup.ps1 first.
  pause
  exit /b 1
)
set PYTHONNOUSERSITE=1
echo Logs are written to "%~dp0logs"
venv\Scripts\python.exe -m app %*
if errorlevel 1 pause
