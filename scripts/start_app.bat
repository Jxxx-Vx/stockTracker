@echo off
rem Start the stock tracker's server now, with no console window. The page is at http://127.0.0.1:8501.
rem Anything the server prints goes to logs\server-console.log; its own log is logs\server.log.
rem A second copy started while one is running exits at once ("Port 8501 is already in use", in the console log).
start "" pythonw "%~dp0run_hidden.pyw" server-console server.py
