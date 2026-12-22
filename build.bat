@echo off
rem Builds "dist\MMR overlay\MMR overlay.exe". Needs: python -m pip install pyinstaller
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean --windowed --name "MMR overlay" --icon icon.ico --add-data "icon.ico;." overlay.pyw
