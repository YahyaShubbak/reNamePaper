@echo off
setlocal

if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    echo Virtual environment ".venv" has not been created yet.
    echo Please run "install.bat" first.
    echo.
    pause
    exit /b 1
)

rem Keep the current folder so that relative paths in the arguments stay valid.
rem -P: never load modules from that folder.
start "" "%~dp0.venv\Scripts\pythonw.exe" -P -m renamepaper %*
endlocal
exit /b 0
