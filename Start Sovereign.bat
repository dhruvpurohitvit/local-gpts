@echo off
rem Sovereign AI - double-click to install (first time) and start.
setlocal
cd /d "%~dp0"
title Sovereign AI

rem Find Python 3.10+ (prefer 3.12). The Microsoft Store "python" stub does not count.
set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python"
)
if defined PY goto :run

echo Python 3.10 or newer is needed and was not found.
where winget >nul 2>nul
if errorlevel 1 goto :manual
choice /C YN /M "Install Python 3.12 now"
if errorlevel 2 goto :manual
winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
rem A fresh install is not on this window's PATH yet, so look where the installer puts it.
for %%P in ("%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%ProgramFiles%\Python312\python.exe") do (
  if not defined PY if exist %%P set "PY=%%~P"
)
if defined PY goto :run_installed
echo.
echo Python is installed. Double-click "Start Sovereign" again.
pause
exit /b 0

:run_installed
"%PY%" sovereign.py %*
if errorlevel 1 pause
exit /b

:manual
echo Get Python 3.12 from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
echo Then double-click "Start Sovereign" again.
pause
exit /b 1

:run
%PY% sovereign.py %*
if errorlevel 1 pause
endlocal
