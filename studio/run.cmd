@echo off
setlocal
cd /d "%~dp0"
python -B -X utf8 panel.py %*
if errorlevel 1 (
    pause
    exit /b 1
)
