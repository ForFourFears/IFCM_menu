@echo off
cd /d "%~dp0"
start "IFCM Menu Server" /min py menu_server.py
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8765/ifcm-digital-menu.html"
