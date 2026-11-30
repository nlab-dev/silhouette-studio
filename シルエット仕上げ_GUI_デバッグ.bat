@echo off
rem Debug launcher: shows the log in this console window as it runs
cd /d "%~dp0worker"
"%~dp0tools\.venv\Scripts\python.exe" gui.pyw
echo.
echo (closed) Log files: %~dp0output\logs
pause
