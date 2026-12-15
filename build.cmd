@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "ZIP=dist\SPFinder-Windows-x64-CPU.zip"
if exist "dist\SPFinder" goto existing
if exist "%ZIP%" goto existing
call setup.cmd build
if errorlevel 1 goto failed
set "PY=.build-venv\Scripts\python.exe"
"%PY%" -m pip install "pyinstaller==6.22.3"
if errorlevel 1 goto failed
"%PY%" -m PyInstaller --clean --onedir --console --name SPFinder ^
  --add-data "web:web" --add-data "LICENSE:." --additional-hooks-dir tools\hooks ^
  --exclude-module numpy._core._multiarray_tests --exclude-module numpy.testing ^
  --exclude-module setuptools --collect-data cloudscraper --hidden-import cloudscraper.interpreters.native launcher.py
if errorlevel 1 goto failed
copy /y README-Windows.txt dist\SPFinder\ >nul || goto failed
"%PY%" tools\windows_notices.py || goto failed
"%PY%" tests\smoke.py dist\SPFinder\SPFinder.exe || goto failed
"%PY%" -m zipfile -c "%ZIP%" dist\SPFinder || goto failed
echo Ready: %ZIP%
popd
exit /b 0
:existing
echo Move previous SPFinder output and ZIP out of dist before rebuilding.
:failed
echo Build failed.
if not defined CI pause
popd
exit /b 1
