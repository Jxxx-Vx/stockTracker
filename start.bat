@echo off
rem One-click start: makes a private Python environment in .venv the first time, installs the requirements
rem (again only when requirements.txt changes), then runs the tracker. The page opens at http://127.0.0.1:8501.
rem Close this window (or press Ctrl+C) to stop it.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Creating the Python environment in .venv ...
  py -3 -m venv .venv 2>nul || python -m venv .venv || (echo Python 3.11+ is needed: https://www.python.org/downloads/ & pause & exit /b 1)
)
fc /b requirements.txt .venv\installed.txt >nul 2>&1 || (
  echo Installing the requirements ...
  .venv\Scripts\python.exe -m pip install --quiet --upgrade pip
  .venv\Scripts\python.exe -m pip install --quiet -r requirements.txt || (pause & exit /b 1)
  copy /y requirements.txt .venv\installed.txt >nul
)
echo Starting the stock tracker at http://127.0.0.1:8501 (the first price download takes a minute) ...
.venv\Scripts\python.exe server.py
pause
