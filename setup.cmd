@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
if not exist .tmp mkdir .tmp
set "ENV_DIR=.venv"
if /I "%~1"=="build" set "ENV_DIR=.build-venv"
set "PY=%ENV_DIR%\Scripts\python.exe"
if exist "%PY%" goto install
where py >nul 2>nul
if errorlevel 1 (
  python -m venv "%ENV_DIR%"
) else (
  py -3 -m venv "%ENV_DIR%"
)
if errorlevel 1 goto failed
:install
"%PY%" -c "import sys; sys.exit(sys.version_info < (3,12) or sys.maxsize < 2**32)"
if errorlevel 1 goto failed
set "REQ=requirements.txt"
set "OTHER=onnxruntime-gpu"
if /I "%~1"=="gpu" (
  set "REQ=requirements-gpu.txt"
  set "OTHER=onnxruntime"
)
"%PY%" -m pip show "%OTHER%" >nul 2>nul
if not errorlevel 1 (
  echo A different ONNX runtime is installed. Use a fresh virtual environment.
  goto failed
)
"%PY%" -m pip install -r "%REQ%"
if errorlevel 1 goto failed
"%PY%" -c "import onnxruntime, spfinder.app"
if errorlevel 1 goto failed
type nul > "%ENV_DIR%\.ready"
popd
exit /b 0
:failed
echo Setup failed. Check 64-bit Python 3.12+, internet access and the Visual C++ runtime.
popd
exit /b 1
