@echo off
setlocal enabledelayedexpansion

echo === FixDL Windows Build Script ===

if not exist ".venv" (
    echo Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 exit /b 1
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 exit /b 1

echo Installing dependencies...
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller pytest
if errorlevel 1 exit /b 1

echo Running automated test suite...
set QT_QPA_PLATFORM=offscreen
python -m pytest -v
if errorlevel 1 (
    echo Tests failed! Aborting PyInstaller build.
    exit /b 1
)

echo Building standalone FixDL.exe with PyInstaller...
pyinstaller --clean --noconfirm FixDL.spec
if errorlevel 1 exit /b 1

if exist "dist\FixDL.exe" (
    echo === Build succeeded: dist\FixDL.exe ===
) else (
    echo Build error: dist\FixDL.exe was not created.
    exit /b 1
)

endlocal
