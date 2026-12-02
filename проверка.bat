@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Yaytsegate self-test
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" (
  echo Preparing Python environment, this takes a minute...
  py -3.12 -m venv .venv 2>/dev/null || python -m venv .venv
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
)
".venv\Scripts\python.exe" selftest.py
echo.
pause
