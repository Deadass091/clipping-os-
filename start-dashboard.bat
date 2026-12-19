@echo off
cd /d "%~dp0"
start "" http://localhost:8787
.venv\Scripts\python.exe -m network.dashboard
