@echo off
setlocal
title MATE - Five provider trial
cd /d "%~dp0" || exit /b 1
"..\Lab\env\Scripts\python.exe" -B team_trial.py
pause
