@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Virtuelle Umgebung ".venv" wurde noch nicht erstellt.
    echo Bitte zuerst "install.bat" ausfuehren!
    echo.
    pause
    exit /b 1
)

start "" "%~dp0.venv\Scripts\pythonw.exe" -m renamepaper %*
endlocal
exit /b 0
