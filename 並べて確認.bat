@echo off
rem Side-by-side check: original (left) vs finished vertical video (right)
start "" "%~dp0tools\.venv\Scripts\pythonw.exe" "%~dp0tools\side_by_side.py"
