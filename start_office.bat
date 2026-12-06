@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Офис запускается без окна (pythonw). Выключить — кнопка ⏻ в офисе.
set PYW=pythonw
if exist "F:\ai_office\agents\comedy\venv\Scripts\pythonw.exe" set PYW=F:\ai_office\agents\comedy\venv\Scripts\pythonw.exe
start "" "%PYW%" office.py
