@echo off
setlocal
cd /d "%~dp0"
set "PYRUN="
if exist "%~dp0python_path.txt" (
  for /f "usebackq delims=" %%P in ("%~dp0python_path.txt") do if not defined PYRUN set "PYRUN="%%P""
)
if not defined PYRUN if exist "%~dp0python\python.exe" set "PYRUN="%~dp0python\python.exe""
if not defined PYRUN (
  where py >nul 2>nul && set "PYRUN=py -3"
)
if not defined PYRUN (
  where python >nul 2>nul && set "PYRUN=python"
)
if not defined PYRUN (
  echo [PhoneRemote] Python 3.9+ was not found.
  echo Install Python from https://www.python.org/downloads/ and check "Add python.exe to PATH",
  echo or write the full path of python.exe into python_path.txt next to this script.
  pause
  exit /b 1
)
%PYRUN% "%~dp0phone_remote.py"
if errorlevel 1 (
  echo.
  echo PhoneRemote exited with an error. See logs\phone_remote.log
  pause
)
