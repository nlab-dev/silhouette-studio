@echo off
rem Silhouette finisher (PC GPU version)
cd /d "%~dp0worker"
start "" "%~dp0tools\.venv\Scripts\pythonw.exe" gui.pyw
