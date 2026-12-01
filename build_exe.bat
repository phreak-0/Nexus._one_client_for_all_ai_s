@echo off
setlocal enabledelayedexpansion
echo ============================================
echo   Nexus M3 - Windows .EXE Build Script
echo ============================================

if not exist .venv (
    echo Creating Python virtual environment...
    python -m venv .venv
)

call .venv\Scripts\activate.bat

echo Installing dependencies...
python -m pip install --upgrade pip
pip install -r requirements.txt

echo Compiling NexusM3.exe with PyInstaller...
pyinstaller ^
  --noconfirm ^
  --clean ^
  --onedir ^
  --windowed ^
  --name "NexusM3" ^
  --hidden-import PySide6.QtWebEngineWidgets ^
  --hidden-import PySide6.QtWebEngineCore ^
  --hidden-import keyring.backends.Windows ^
  main.py

echo.
if exist "dist\NexusM3\NexusM3.exe" (
    echo Build succeeded! Run it from:
    echo   %cd%\dist\NexusM3\NexusM3.exe
    echo Keep the whole NexusM3 folder together; zip it to share.
) else (
    echo Build failed. Check the output above for errors.
)
pause
