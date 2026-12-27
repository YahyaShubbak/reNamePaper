@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

cd /d "%~dp0"

set "CLI_MODE=%~1"
set "VENV_DIR=%~dp0.venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"
set "VENV_PYTHONW=%VENV_DIR%\Scripts\pythonw.exe"
REM While .venv is being recreated, the working one is kept in .venv.old until the new one passed its self-test
set "VENV_OLD=%~dp0.venv.old"
set "VENV_READY_FILE=%VENV_DIR%\.renamepaper-ready"
set "RECREATING=0"
set "HELPER=%~dp0scripts\installer_helper.py"
set "APPDATA_RP=%APPDATA%\RenamePaper"
set "SHARED_MODELS=%LOCALAPPDATA%\models"

echo ====================================================================
echo   ReNamePaper - Local Installer / Updater / Uninstaller (Windows)
echo ====================================================================
echo.

REM --- A recreation that was interrupted halfway leaves .venv.old behind ---
if exist "%VENV_OLD%" call :recover_interrupted_recreation

REM --- Detect newest compatible Python version (supported: 3.11 to 3.14) ---
call :find_newest_python

REM --- Check if an existing installation is present ---
if exist "%VENV_PYTHON%" (
    goto :existing_install_menu
) else (
    goto :fresh_install
)

REM ====================================================================
REM  MODE 1: FRESH INSTALLATION
REM ====================================================================
:fresh_install
if not defined BEST_PY_EXE (
    echo [ERROR] No compatible Python version found on this system.
    echo         Required: Python 3.11 to 3.14 ^(for PyMuPDF / PySide6^).
    echo.
    echo Please install e.g. Python 3.14 or 3.13 from:
    echo   https://www.python.org/downloads/
    echo and enable "Add Python to PATH" during setup.
    echo.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)

echo [OK] Newest compatible Python found on this system:
echo      Python !BEST_PY_VER!  (!BEST_PY_EXE!)
echo      (Compatible range for all packages: Python 3.11 - 3.14)
echo.
echo What this installer will do:
echo   1. Create an isolated virtual environment (.venv) using Python !BEST_PY_VER! in:
echo      "%VENV_DIR%"
echo      (venv links to your base Python interpreter and isolates all packages)
echo   2. Install ReNamePaper and all required packages ONLY inside ".venv":
echo      - PySide6-Essentials  (Desktop GUI)
echo      - PyMuPDF             (Local PDF text ^& abstract extraction)
echo      - requests            (Crossref DOI lookup ^& local AI connector)
echo   3. Verify package dependencies (pip check) and run a self-test.
echo   4. Optional: Download the official llama.cpp engine (~25 MB) + local AI model:
echo      - Gemma 4 E2B (~3.1 GB, needs ~3 GB free RAM, fast - Default)
echo      - Qwen3.5-4B  (~2.7 GB, needs ~4 GB free RAM, slower, more accurate titles - Optional)
echo      for semantic title/abstract summarization and metadata fallback (no Ollama).
echo   5. Optional: Create a Desktop shortcut for ReNamePaper.
echo.
echo Note: Your system-wide / Conda Python packages will NOT be modified.
echo.

call :ask_yes_no "Start installation now?"
if !ANSWER!==0 (
    echo.
    echo Installation cancelled.
    exit /b 0
)

:build_venv
echo.
echo [1/4] Creating virtual environment (.venv) with Python !BEST_PY_VER! ...
"!BEST_PY_EXE!" -m venv "%VENV_DIR%"
if !errorlevel! neq 0 (
    echo [ERROR] Failed to create virtual environment ".venv".
    goto :build_failed
)
echo [OK] Virtual environment created.

echo.
echo [2/4] Updating pip inside ".venv" ...
"%VENV_PYTHON%" -m pip install --upgrade pip --quiet
if !errorlevel! neq 0 (
    echo [WARNING] pip upgrade failed, continuing anyway...
)

echo.
echo [3/4] Installing packages from requirements.txt ...
"%VENV_PYTHON%" -m pip install -r requirements.txt
if !errorlevel! neq 0 (
    echo [ERROR] Package installation failed.
    goto :build_failed
)

"%VENV_PYTHON%" -m pip install --no-deps -e .
if !errorlevel! neq 0 (
    echo [ERROR] Failed to install ReNamePaper package.
    goto :build_failed
)

echo.
echo [4/4] Checking dependencies ^& running self-test ...
"%VENV_PYTHON%" -m pip check
if !errorlevel! neq 0 (
    echo [WARNING] pip check reported notices ^(see above^).
)

"%VENV_PYTHON%" -c "import PySide6, pymupdf, requests, renamepaper"
if !errorlevel! neq 0 (
    echo [ERROR] Self-test failed.
    goto :build_failed
)
echo [OK] All modules loaded and ready.
type nul > "%VENV_READY_FILE%"
if !RECREATING!==1 (
    set "RECREATING=0"
    rmdir /s /q "%VENV_OLD%"
    goto :after_recreate
)

REM --- Optional: Download local AI model (Gemma 4 E2B or optional Qwen3.5-4B) ---
echo.
"%VENV_PYTHON%" "%HELPER%" model-status
if !errorlevel! neq 0 (
    if /i not "%CLI_MODE%"=="--no-prompt" (
        call :ask_ai_model_choice
        if not "!MODEL_CHOICE!"=="none" (
            "%VENV_PYTHON%" "%HELPER%" download-model !MODEL_CHOICE!
        )
    )
)

echo.
echo ====================================================================
echo   Installation complete
echo ====================================================================
echo.
echo You can launch ReNamePaper anytime via "start.bat".
echo.

if /i "%CLI_MODE%"=="--no-prompt" (
    exit /b 0
)

call :ask_yes_no "Create a Desktop shortcut for ReNamePaper?"
if !ANSWER!==1 (
    call :create_desktop_shortcut
)

echo.
call :ask_yes_no "Launch ReNamePaper now?"
if !ANSWER!==1 (
    start "" "%VENV_PYTHONW%" -m renamepaper
)
exit /b 0


REM ====================================================================
REM  MODE 2: EXISTING INSTALLATION DETECTED -> UPDATE OR REMOVE
REM ====================================================================
:existing_install_menu
for /f "delims=" %%v in ('"%VENV_PYTHON%" --version 2^>^&1') do set "CUR_VENV_PY=%%v"
echo Existing installation found in: "%VENV_DIR%"
echo   Active Python in .venv       : !CUR_VENV_PY!
if defined BEST_PY_VER (
    echo   Newest compatible system Py. : Python !BEST_PY_VER! ^(supported: 3.11 - 3.14^)
)
"%VENV_PYTHON%" "%HELPER%" model-status
echo.

if /i "%CLI_MODE%"=="--check-update" goto :do_update_check_only
if /i "%CLI_MODE%"=="--no-prompt" goto :do_update

echo What would you like to do?
echo   [U] Update  - Checks which packages can be updated safely without breaking
echo                 dependencies, and looks for a new ReNamePaper version.
echo   [R] Remove  - Cleanly removes ".venv" (and optionally shortcut, AI model,
echo                 and settings) from your system.
echo   [N] Cancel
echo.
set "ACTION="
set /p ACTION="Choose an option (update / remove / n) [Enter = update]: "
if not defined ACTION set "ACTION=update"

if /i "!ACTION!"=="u" goto :do_update
if /i "!ACTION!"=="update" goto :do_update
if /i "!ACTION!"=="r" goto :do_remove
if /i "!ACTION!"=="remove" goto :do_remove
if /i "!ACTION!"=="n" goto :cancelled
if /i "!ACTION!"=="cancel" goto :cancelled

echo Invalid choice "!ACTION!". Cancelled.
exit /b 1


REM ====================================================================
REM  UPDATE (conflict-free)
REM ====================================================================
:do_update_check_only
"%VENV_PYTHON%" "%HELPER%" check-updates
exit /b 0

:do_update
echo.
echo --- Update Mode ---
echo What this update will do:
echo   1. Uses pip's dependency resolver (dry-run) to check which packages can be
echo      upgraded safely without violating dependency constraints.
echo   2. After your confirmation, upgrades only those conflict-free packages,
echo      and verifies consistency (pip check).
echo      It does not download a new ReNamePaper version, but tells you if there is one.
echo   3. Checks whether a local AI model (Gemma 4 E2B or Qwen3.5-4B) is installed.
echo.

"%VENV_PYTHON%" "%HELPER%" check-app-version
echo.

REM Notify if a newer compatible Python version is available on the system
if defined BEST_PY_VER (
    "%VENV_PYTHON%" "%HELPER%" is-newer !BEST_PY_VER! >nul 2>&1
    if !errorlevel!==0 (
        echo [INFO] A newer compatible Python version is available on your system:
        echo        Current in .venv: !CUR_VENV_PY!   ^|   Available: Python !BEST_PY_VER!
        if /i not "%CLI_MODE%"=="--no-prompt" (
            call :ask_yes_no "Recreate .venv cleanly using Python !BEST_PY_VER!?"
            if !ANSWER!==1 (
                goto :recreate_venv
            )
        )
        echo.
    )
)

:check_package_updates
"%VENV_PYTHON%" "%HELPER%" check-updates
set "UPD_CODE=!errorlevel!"
echo.

if !UPD_CODE!==10 (
    call :ask_yes_no "Install the conflict-free package updates listed above now?"
    if !ANSWER!==1 (
        "%VENV_PYTHON%" "%HELPER%" apply-updates
        if !errorlevel! neq 0 (
            if /i not "%CLI_MODE%"=="--no-prompt" pause
            exit /b 1
        )
    ) else (
        echo Package updates skipped.
    )
) else if !UPD_CODE!==0 (
    echo No package updates needed.
) else (
    echo [WARNING] Could not check for updates ^(possibly offline^).
)

:after_recreate
echo.
echo Refreshing ReNamePaper package installation ...
"%VENV_PYTHON%" -m pip install --no-deps -e . --quiet
"%VENV_PYTHON%" -c "import PySide6, pymupdf, requests, renamepaper"
if !errorlevel! neq 0 (
    echo [ERROR] Post-update self-test failed.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)
"%VENV_PYTHON%" "%HELPER%" update-engine
echo [OK] Update finished. ReNamePaper is ready.

if /i not "%CLI_MODE%"=="--no-prompt" (
    echo.
    "%VENV_PYTHON%" "%HELPER%" model-status >nul 2>&1
    if !errorlevel! neq 0 (
        call :ask_ai_model_choice
        if not "!MODEL_CHOICE!"=="none" (
            "%VENV_PYTHON%" "%HELPER%" download-model !MODEL_CHOICE!
        )
    )
    echo.
    call :ask_yes_no "Launch ReNamePaper now?"
    if !ANSWER!==1 (
        start "" "%VENV_PYTHONW%" -m renamepaper
    )
)
exit /b 0


REM ====================================================================
REM  RECREATE .venv (keeps the previous one until the new one works)
REM ====================================================================
:recreate_venv
"!BEST_PY_EXE!" -c "import venv, ensurepip" >nul 2>&1
if !errorlevel! neq 0 (
    echo [INFO] Python !BEST_PY_VER! is missing the venv/ensurepip module. Keeping the current .venv.
    echo.
    goto :check_package_updates
)
if exist "%VENV_OLD%" rmdir /s /q "%VENV_OLD%"
REM If .venv.old still exists, "move" would put .venv inside it
if not exist "%VENV_OLD%" move "%VENV_DIR%" "%VENV_OLD%" >nul 2>&1
if exist "%VENV_DIR%" (
    echo [ERROR] Could not replace .venv. Please close ReNamePaper first. Nothing was changed.
    pause
    exit /b 1
)
set "RECREATING=1"
goto :build_venv

:build_failed
if !RECREATING!==1 (
    set "RECREATING=0"
    if exist "%VENV_DIR%" rmdir /s /q "%VENV_DIR%"
    move "%VENV_OLD%" "%VENV_DIR%" >nul
    echo.
    echo [ERROR] The new environment could not be set up.
    echo         The previous installation was restored and works as before.
)
if /i not "%CLI_MODE%"=="--no-prompt" pause
exit /b 1

:recover_interrupted_recreation
if exist "%VENV_READY_FILE%" if exist "%VENV_PYTHON%" (
    rmdir /s /q "%VENV_OLD%"
    exit /b 0
)
if exist "%VENV_DIR%" rmdir /s /q "%VENV_DIR%"
move "%VENV_OLD%" "%VENV_DIR%" >nul
echo [INFO] Restored the previous installation after an interrupted update.
echo.
exit /b 0


REM ====================================================================
REM  REMOVE (Uninstallation)
REM ====================================================================
:do_remove
echo.
echo --- Uninstall (Remove) ---
echo What this will do:
echo   1. Completely remove the virtual environment ".venv" from this folder.
echo   2. Remove the Desktop shortcut "ReNamePaper.lnk" (if present).
echo   3. Ask separately whether to delete saved settings ^& local AI model in:
echo      "%APPDATA_RP%"
echo      "%SHARED_MODELS%"
echo   Note: Your PDF files and source code will NOT be touched.
echo.

call :ask_yes_no "Really remove the virtual environment (.venv) now?"
if !ANSWER!==0 (
    echo.
    echo Uninstallation cancelled.
    exit /b 0
)

echo.
echo Removing ".venv" ...
rmdir /s /q "%VENV_DIR%"
if exist "%VENV_DIR%" (
    echo [ERROR] Could not completely delete ".venv".
    echo         Please close all running ReNamePaper windows and try again.
    pause
    exit /b 1
)
echo [OK] Virtual environment ".venv" removed.

REM Remove Desktop shortcut if present
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$p = Join-Path ([Environment]::GetFolderPath('Desktop')) 'ReNamePaper.lnk'; if (Test-Path $p) { Remove-Item -Force $p; Write-Output '[OK] Desktop shortcut removed.' }"

REM Healthpy uses the Qwen model as well if it has put its own part of it into the shared folder
set "GEMMA=%SHARED_MODELS%\gemma-4-E2B-it-Q4_K_M.gguf"
set "QWEN=%SHARED_MODELS%\Qwen3.5-4B-Q4_K_M.gguf"
set "OLD_QWEN=%APPDATA_RP%\models\Qwen3.5-4B-Q4_K_M.gguf"
set "HEALTHPY_FILE=%SHARED_MODELS%\Qwen3.5-4B-mmproj-F16.gguf"

REM Optional: Delete settings & local AI model (default: No to protect download)
if exist "%APPDATA_RP%" (
    echo.
    echo The folder "%APPDATA_RP%" contains saved settings,
    echo custom journal abbreviations, the AI engine, and AI models of earlier versions.
    set "DEL_DATA="
    set /p DEL_DATA="Delete this folder as well? [y/N] (Enter = No): "
    if /i "!DEL_DATA!"=="yes" set "DEL_DATA=y"
    if /i "!DEL_DATA!"=="y" (
        if exist "%HEALTHPY_FILE%" if exist "%OLD_QWEN%" if not exist "%QWEN%" move "%OLD_QWEN%" "%QWEN%" >nul
        rmdir /s /q "%APPDATA_RP%"
        echo [OK] "%APPDATA_RP%" deleted.
    ) else (
        echo [INFO] Settings were kept.
    )
)

REM Other programs may keep their models in this folder too: exact names only
set "DEL_QWEN=1"
if exist "%QWEN%" if exist "%HEALTHPY_FILE%" (
    set "DEL_QWEN=0"
    echo.
    echo [INFO] "%QWEN%" stays, because Healthpy uses it too.
)
set "HAS_MODELS=0"
if exist "%GEMMA%" set "HAS_MODELS=1"
if exist "%GEMMA%.part" set "HAS_MODELS=1"
if exist "%QWEN%.part" set "HAS_MODELS=1"
if "%DEL_QWEN%"=="1" if exist "%QWEN%" set "HAS_MODELS=1"
if "%HAS_MODELS%"=="1" (
    echo.
    echo The folder "%SHARED_MODELS%" contains
    echo downloaded AI models ^(~2.7 - 5.8 GB^) of ReNamePaper.
    set "DEL_MODELS="
    set /p DEL_MODELS="Delete these models as well? [y/N] (Enter = No): "
    if /i "!DEL_MODELS!"=="yes" set "DEL_MODELS=y"
    if /i "!DEL_MODELS!"=="y" (
        if exist "%GEMMA%" del /q "%GEMMA%"
        if exist "%GEMMA%.part" del /q "%GEMMA%.part"
        if exist "%QWEN%.part" del /q "%QWEN%.part"
        if "%DEL_QWEN%"=="1" if exist "%QWEN%" del /q "%QWEN%"
        rmdir "%SHARED_MODELS%" 2>nul
        set "LEFT="
        if exist "%GEMMA%" set "LEFT=1"
        if "%DEL_QWEN%"=="1" if exist "%QWEN%" set "LEFT=1"
        if defined LEFT (
            echo [WARN] Not all AI models could be deleted, perhaps a program is still using them.
        ) else (
            echo [OK] AI models deleted.
        )
    ) else (
        echo [INFO] AI models were kept.
    )
)

echo.
echo ====================================================================
echo   Uninstallation complete
echo ====================================================================
echo.
if /i not "%CLI_MODE%"=="--no-prompt" pause
exit /b 0


:cancelled
echo.
echo Operation cancelled.
exit /b 0


REM ====================================================================
REM  HELPER FUNCTIONS
REM ====================================================================

:ask_ai_model_choice
echo.
echo For high-quality semantic summaries of long titles (including abstract)
echo and metadata fallback, ReNamePaper can download a local AI model (no Ollama):
echo   [1] Gemma 4 E2B (Default)  - ~3.1 GB download, needs ~3 GB free RAM, fast (Recommended)
echo   [2] Qwen3.5-4B  (Optional) - ~2.7 GB download, needs ~4 GB free RAM, slower, more accurate titles
echo   [3] Both                   - ~5.8 GB download, Gemma 4 E2B active, switch anytime in Settings
echo                                (only the active model is loaded into RAM)
echo   [N] Skip                   - Use fast 0 MB offline rule-based shortener instead
echo.
echo   Engine source: https://github.com/ggml-org/llama.cpp/releases (MIT, ~25 MB)
echo   Model sources: https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF (Apache-2.0)
echo                  https://huggingface.co/unsloth/Qwen3.5-4B-GGUF (Apache-2.0)
echo   (You can download, switch, or delete models anytime later in Settings.)
echo.
:ask_ai_model_loop
set "_MRESP="
set /p _MRESP="Choose AI model [1 = Gemma 4 E2B / 2 = Qwen3.5-4B / 3 = both / n = skip] (Enter = 1): "
if not defined _MRESP (
    set "MODEL_CHOICE=gemma-4-e2b"
    exit /b 0
)
if /i "!_MRESP!"=="1" set "MODEL_CHOICE=gemma-4-e2b" & exit /b 0
if /i "!_MRESP!"=="gemma" set "MODEL_CHOICE=gemma-4-e2b" & exit /b 0
if /i "!_MRESP!"=="y" set "MODEL_CHOICE=gemma-4-e2b" & exit /b 0
if /i "!_MRESP!"=="yes" set "MODEL_CHOICE=gemma-4-e2b" & exit /b 0
if /i "!_MRESP!"=="2" (
    echo [NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis and unloads automatically after 60 s idle.
    set "MODEL_CHOICE=qwen3.5-4b"
    exit /b 0
)
if /i "!_MRESP!"=="4b" (
    echo [NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis and unloads automatically after 60 s idle.
    set "MODEL_CHOICE=qwen3.5-4b"
    exit /b 0
)
if /i "!_MRESP!"=="3" (
    echo [NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis when selected in Settings.
    set "MODEL_CHOICE=both"
    exit /b 0
)
if /i "!_MRESP!"=="b" (
    echo [NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis when selected in Settings.
    set "MODEL_CHOICE=both"
    exit /b 0
)
if /i "!_MRESP!"=="both" (
    echo [NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis when selected in Settings.
    set "MODEL_CHOICE=both"
    exit /b 0
)
if /i "!_MRESP!"=="n" set "MODEL_CHOICE=none" & exit /b 0
if /i "!_MRESP!"=="no" set "MODEL_CHOICE=none" & exit /b 0
if /i "!_MRESP!"=="skip" set "MODEL_CHOICE=none" & exit /b 0
echo Please enter 1 (or Enter) for Gemma 4 E2B, 2 for Qwen3.5-4B, 3 for both, or n to skip.
goto :ask_ai_model_loop


:ask_yes_no
REM Usage: call :ask_yes_no "Question?" -> sets ANSWER=1 (Yes) or ANSWER=0 (No)
if /i "%CLI_MODE%"=="--no-prompt" (
    set "ANSWER=1"
    exit /b 0
)
set "_PROMPT=%~1"
set "_RESP="
set /p _RESP="!_PROMPT! [Y/n] (Enter = Yes): "
if not defined _RESP (
    set "ANSWER=1"
    exit /b 0
)
if /i "!_RESP!"=="y" set "ANSWER=1" & exit /b 0
if /i "!_RESP!"=="yes" set "ANSWER=1" & exit /b 0
if /i "!_RESP!"=="n" set "ANSWER=0" & exit /b 0
if /i "!_RESP!"=="no" set "ANSWER=0" & exit /b 0
echo Please enter Y (or press Enter) for Yes, or n for No.
goto :ask_yes_no


:create_desktop_shortcut
set "RP_SC_TARGET=%VENV_PYTHONW%"
set "RP_SC_WORKDIR=%~dp0"
set "RP_SC_ICON=%~dp0src\renamepaper\gui\app_icon.ico"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$WshShell = New-Object -ComObject WScript.Shell; " ^
    "$Desktop = [Environment]::GetFolderPath('Desktop'); " ^
    "$Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop 'ReNamePaper.lnk')); " ^
    "$Shortcut.TargetPath = $env:RP_SC_TARGET; " ^
    "$Shortcut.Arguments = '-m renamepaper'; " ^
    "$Shortcut.WorkingDirectory = $env:RP_SC_WORKDIR; " ^
    "if (Test-Path $env:RP_SC_ICON) { $Shortcut.IconLocation = ($env:RP_SC_ICON + ',0') }; " ^
    "$Shortcut.Description = 'ReNamePaper - Rename PDF Papers and Books'; " ^
    "$Shortcut.Save()"
if !errorlevel!==0 (
    echo [OK] Desktop shortcut "ReNamePaper" created.
) else (
    echo [WARNING] Could not create Desktop shortcut.
)
exit /b 0


:find_newest_python
REM Find the newest installed Python version in the supported range 3.11 - 3.14
set "BEST_PY_VER="
set "BEST_PY_EXE="
set "BEST_PY_SCORE=0"

REM 1) Windows Python Launcher (py -3.14 .. py -3.11)
where py >nul 2>&1
if !errorlevel!==0 (
    for %%V in (3.14 3.13 3.12 3.11) do (
        call :probe_py_launcher %%V
    )
)

REM 2) All python.exe on PATH
for /f "delims=" %%P in ('where python 2^>nul') do (
    call :probe_py_exe "%%P"
)

REM 3) Common Windows install locations
for %%D in (
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "C:\Python314\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
    "%USERPROFILE%\miniconda3\python.exe"
    "%USERPROFILE%\anaconda3\python.exe"
    "%LOCALAPPDATA%\miniconda3\python.exe"
) do (
    if exist "%%~D" (
        call :probe_py_exe "%%~D"
    )
)
exit /b 0


:probe_py_launcher
set "_LVER=%~1"
set "_TMP_PY=%TEMP%\rp_py_probe.tmp"
py -!_LVER! "%HELPER%" probe-python >"!_TMP_PY!" 2>nul
if !errorlevel!==0 call :read_probe_tmp "!_TMP_PY!"
del /q "!_TMP_PY!" >nul 2>&1
exit /b 0


:probe_py_exe
set "_PEXE=%~1"
set "_TMP_PY=%TEMP%\rp_py_probe.tmp"
"!_PEXE!" "%HELPER%" probe-python >"!_TMP_PY!" 2>nul
if !errorlevel!==0 call :read_probe_tmp "!_TMP_PY!"
del /q "!_TMP_PY!" >nul 2>&1
exit /b 0


:read_probe_tmp
for /f "usebackq tokens=1,2,3 delims=;" %%a in ("%~1") do (
    set "_SCORE=%%a"
    set "_VER=%%b"
    set "_EXE=%%c"
    if defined _SCORE (
        if !_SCORE! gtr !BEST_PY_SCORE! (
            set "BEST_PY_SCORE=!_SCORE!"
            set "BEST_PY_VER=!_VER!"
            set "BEST_PY_EXE=!_EXE!"
        )
    )
)
exit /b 0
