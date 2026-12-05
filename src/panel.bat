@echo off
rem tracker control panel: status, report, start/stop collector, cleanup.
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" panel.py
if errorlevel 1 pause
