@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 goto :failed
)
".venv\Scripts\python.exe" -c "from importlib.metadata import version; from crossdesk import __version__; import pystray, customtkinter; from PIL import Image; import sys; sys.exit(version('crossdesk') != __version__)" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -e .
    if errorlevel 1 goto :failed
)
start "" ".venv\Scripts\pythonw.exe" -m crossdesk
exit /b 0
:failed
echo.
echo CrossDesk could not start. Install Python 3.11+ with Tcl/Tk and add Python to PATH.
pause
exit /b 1
