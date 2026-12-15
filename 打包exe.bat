@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PY=%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe
if not exist "%PY%" set PY=python

set "ICON=assets\lspd-brand.png"
if exist "assets\app.ico" set "ICON=assets\app.ico"

"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "洛圣都警察局报告填写器" ^
  --icon "%ICON%" ^
  --add-data "assets/institutions.json;assets" ^
  --add-data "assets/default_penal_code.json;assets" ^
  --add-data "assets/lspd-brand.png;assets" ^
  --add-data "assets/opening_animation.png;assets" ^
  --add-data "LICENSE;." ^
  --exclude-module PySide6 ^
  --exclude-module shiboken6 ^
  lapd_report_app.py
if errorlevel 1 exit /b %errorlevel%

echo.
echo 打包完成，可执行文件位于 dist 目录。
pause

