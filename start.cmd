@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist ".venv\.ready" (
  call setup.cmd
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" launcher.py
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo SPFinder could not start. See the message above.
if not defined CI pause
popd
exit /b 1
