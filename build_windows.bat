@echo off
REM Builds dist\TruncatedImageRecovery\TruncatedImageRecovery.exe. Requires Python 3.10+ for Windows.
python -m venv .venv || exit /b 1
call .venv\Scripts\activate.bat
pip install -r requirements-gui.txt || exit /b 1
pyinstaller --onedir --windowed --noupx --name TruncatedImageRecovery recovery_gui.py || exit /b 1
echo Built: dist\TruncatedImageRecovery\TruncatedImageRecovery.exe
