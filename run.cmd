@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto python
py -3 -B app.py --open
if errorlevel 1 pause
exit /b
:python
where python >nul 2>nul
if errorlevel 1 goto missing
python -B app.py --open
if errorlevel 1 pause
exit /b
:missing
echo Install Python 3.10 or newer, then run this file again.
pause
exit /b 1
