@echo off
setlocal
set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"
chcp 65001 >nul
cd /d "%DIR%"
python -X utf8 start.py %*
if errorlevel 1 pause
