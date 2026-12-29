@echo off
rem Installs and starts the program in this folder (Windows). See --help.
rem
rem This file only makes sure that uv and a Python are there; everything else is
rem in scripts\launcher.py. Both are the same in every project and maintained in
rem the "launcher" folder, so change them there.
rem
rem Rules: ASCII only, CRLF line ends, no paths inside of ( ) blocks (a folder
rem name may contain a bracket), no delayed expansion (it may contain a "!").
setlocal EnableExtensions DisableDelayedExpansion
set "UV_VERSION=0.14.0"
rem The newest one that the projects allow, otherwise uv downloads a second one for them
set "PYTHON_VERSION=3.14"
set "LAUNCHER_STARTER=%~f0"

set "ASSUME_YES="
rem Not "for %%a in (%*)": a file dropped on this one may be called scan(1).pdf.
:next_arg
if "%~1"=="--install" goto skip_arg
if "%~1"=="--update" goto skip_arg
if "%~1"=="--uninstall" goto skip_arg
if not "%~1"=="--yes" goto args_done
set "ASSUME_YES=1"
:skip_arg
shift /1
goto next_arg
:args_done

call :find_uv
if defined UV goto python
echo This program needs uv, which installs Python and the packages into this folder.
echo More about uv: https://docs.astral.sh/uv/
call :confirm "Install uv now?"
if errorlevel 1 goto no_uv
set "UV_NO_MODIFY_PATH=1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/%UV_VERSION%/install.ps1 | iex"
set "UV_NO_MODIFY_PATH="
call :find_uv
if defined UV goto python
:no_uv
echo.
echo uv is missing, so the program cannot start.
goto failed

:python
"%UV%" --no-config python find --system ">=3.11" >nul 2>&1
if not errorlevel 1 goto launch
call :confirm "Python 3.11 or newer is missing. Download it with uv (only for your user)?"
if errorlevel 1 goto failed
"%UV%" --no-config python install %PYTHON_VERSION%
if errorlevel 1 goto failed

:launch
rem One line: an update may replace this file while it is running, and cmd reads
rem the next line from the new one. The numbers are needed: "exit /b" alone tells
rem the caller, for example GitHub, that all went well even after an error.
"%UV%" --no-config run --quiet --script "%~dp0scripts\launcher.py" %* && exit /b 0 || exit /b 1

:failed
if not defined ASSUME_YES pause
exit /b 1

:find_uv
set "UV="
for /f "delims=" %%p in ('where uv.exe 2^>nul') do if not defined UV if exist "%%p" set "UV=%%p"
if not defined UV if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV=%USERPROFILE%\.cargo\bin\uv.exe"
exit /b 0

rem Enter means yes, the end of input means no.
:confirm
if defined ASSUME_YES exit /b 0
rem set /p treats Enter and the end of input alike, so look for a keyboard first.
powershell -NoProfile -Command "exit [int][Console]::IsInputRedirected"
if errorlevel 1 exit /b 1
:ask
set "ANSWER="
set /p "ANSWER=%~1 [Y/n] "
if not defined ANSWER exit /b 0
if /i "%ANSWER%"=="y" exit /b 0
if /i "%ANSWER%"=="yes" exit /b 0
if /i "%ANSWER%"=="j" exit /b 0
if /i "%ANSWER%"=="ja" exit /b 0
if /i "%ANSWER%"=="n" exit /b 1
if /i "%ANSWER%"=="no" exit /b 1
if /i "%ANSWER%"=="nein" exit /b 1
echo Please answer y or n.
goto ask
