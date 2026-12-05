@echo off
rem Starts the tracker collector in the background: one snapshot every 5 minutes until shutdown.
rem Put a shortcut to this file in your Startup folder (Win+R, type shell:startup) so it runs at every login.
rem Safe to double-click again: a second copy notices the first one and exits.
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0collector.py" --loop 300
