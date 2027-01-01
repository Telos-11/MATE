@echo off
setlocal
title MATE - Connect Claude Code and GitHub Copilot
cd /d "%~dp0" || exit /b 1
if exist "Core\connect_accounts.py" cd /d "Core"
if not exist "connect_accounts.py" exit /b 1
"..\Lab\env\Scripts\python.exe" -B connect_accounts.py
if errorlevel 1 (
    echo Connection pending. Check the provider message above.
) else (
    echo Both providers replied through MATE. Refresh Connections in MATE.
)
pause
