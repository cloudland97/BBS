@echo off
setlocal

cd /d "%~dp0"

py -3.14 --version > nul 2>&1
if errorlevel 1 (
    echo Python 3.14 was not found via py launcher.
    echo Install Python 3.14 first, then rerun this script.
    exit /b 1
)

set "PYBOT=py -3.14"
echo Using: py -3.14

if exist .venv (
    echo Removing old .venv...
    rmdir /s /q .venv
)

echo Creating .venv...
%PYBOT% -m venv .venv
if errorlevel 1 exit /b 1

echo Upgrading pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 exit /b 1

echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -r requirements-dev.txt -c requirements.lock
if errorlevel 1 exit /b 1

echo Done.
echo Start the bot with run.bat

endlocal
