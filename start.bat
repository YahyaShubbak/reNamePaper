@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Virtual environment ".venv" has not been created yet.
    echo Please run "install.bat" first.
    echo.
    pause
    exit /b 1
)

start "" "%~dp0.venv\Scripts\pythonw.exe" -m renamepaper %*
endlocal
exit /b 0
