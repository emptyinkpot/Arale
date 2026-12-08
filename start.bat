@echo off
setlocal
set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"
chcp 65001 >nul
cd /d "%DIR%"
if /i "%~1"=="--tui" (
  shift
  python -X utf8 start.py %1 %2 %3 %4 %5 %6 %7 %8 %9
  if errorlevel 1 pause
  exit /b %errorlevel%
)
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw -X utf8 ui\gui_server.py %*
  exit /b 0
)
python -X utf8 ui\gui_server.py %*
if errorlevel 1 pause
