@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

cd /d "%~dp0"

set "CLI_MODE=%~1"
set "VENV_DIR=%~dp0.venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"
set "VENV_PYTHONW=%VENV_DIR%\Scripts\pythonw.exe"
set "HELPER=%~dp0scripts\installer_helper.py"
set "APPDATA_RP=%APPDATA%\RenamePaper"

echo ====================================================================
echo   RenamePaper - Lokaler Installer / Updater / Deinstaller (venv)
echo ====================================================================
echo.

REM --- Neueste kompatible Python-Version ermitteln (erlaubt: 3.11 bis 3.14) ---
call :find_newest_python

REM --- Pruefen, ob bereits eine Installation existiert ---
if exist "%VENV_PYTHON%" (
    goto :existing_install_menu
) else (
    goto :fresh_install
)

REM ====================================================================
REM  MODUS 1: NEUINSTALLATION
REM ====================================================================
:fresh_install
if not defined BEST_PY_EXE (
    echo [FEHLER] Keine kompatible Python-Version gefunden.
    echo          Benoetigt wird Python 3.11 bis 3.14 ^(wegen PyMuPDF/PySide6^).
    echo.
    echo Bitte installiere z. B. Python 3.14 oder 3.13 von:
    echo   https://www.python.org/downloads/
    echo und aktiviere bei der Installation "Add Python to PATH".
    echo.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)

echo [OK] Neueste kompatible Python-Version auf diesem System:
echo      Python !BEST_PY_VER!  (!BEST_PY_EXE!)
echo      (Kompatibler Bereich aller Pakete: Python 3.11 - 3.14)
echo.
echo Was bei der Installation gemacht wird:
echo   1. Erstellt eine saubere, isolierte virtuelle Umgebung (venv) in:
echo      "%VENV_DIR%"
echo   2. Installiert RenamePaper und alle benoetigten Pakete NUR in ".venv":
echo      - PySide6-Essentials  (Desktop-Oberflaeche)
echo      - PyMuPDF             (lokales Auslesen von PDF-Text ^& Abstract)
echo      - requests            (Crossref DOI-Abfrage ^& lokaler KI-Connector)
echo   3. Prueft alle Abhaengigkeiten (pip check) und fuehrt einen Selbsttest aus.
echo   4. Optional: Laedt die offizielle llama.cpp-Engine (~25 MB) + Qwen3.5-2B (~1,3 GB)
echo      fuer inhaltliche Titel-Zusammenfassungen herunter (ohne Ollama).
echo   5. Optional: Erstellt eine Desktop-Verknuepfung fuer RenamePaper.
echo.
echo Hinweis: Systemweite Python-Pakete werden NICHT veraendert.
echo.

call :ask_yes_no "Installation jetzt starten?"
if !ANSWER!==0 (
    echo.
    echo Installation wurde abgebrochen.
    exit /b 0
)

echo.
echo [1/4] Erstelle virtuelle Umgebung (.venv) mit Python !BEST_PY_VER! ...
"!BEST_PY_EXE!" -m venv "%VENV_DIR%"
if !errorlevel! neq 0 (
    echo [FEHLER] Konnte virtuelle Umgebung ".venv" nicht erstellen.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)
echo [OK] Virtuelle Umgebung erstellt.

echo.
echo [2/4] Aktualisiere pip in ".venv" ...
"%VENV_PYTHON%" -m pip install --upgrade pip --quiet
if !errorlevel! neq 0 (
    echo [WARNUNG] pip-Upgrade fehlgeschlagen, fahre trotzdem fort...
)

echo.
echo [3/4] Installiere Pakete aus requirements.txt ...
"%VENV_PYTHON%" -m pip install -r requirements.txt
if !errorlevel! neq 0 (
    echo [FEHLER] Installation der Pakete fehlgeschlagen.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)

"%VENV_PYTHON%" -m pip install --no-deps -e .
if !errorlevel! neq 0 (
    echo [FEHLER] Installation von RenamePaper fehlgeschlagen.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)

echo.
echo [4/4] Pruefe Abhaengigkeiten ^& fuehre Selbsttest aus ...
"%VENV_PYTHON%" -m pip check
if !errorlevel! neq 0 (
    echo [WARNUNG] pip check hat Hinweise gemeldet ^(siehe oben^).
)

"%VENV_PYTHON%" -c "import PySide6, pymupdf, requests, renamepaper"
if !errorlevel! neq 0 (
    echo [FEHLER] Selbsttest fehlgeschlagen.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)
echo [OK] Alle Module geladen und einsatzbereit.

REM --- Optional: Lokales KI-Modell Qwen3.5-2B herunterladen ---
echo.
"%VENV_PYTHON%" "%HELPER%" model-status
if !errorlevel! neq 0 (
    echo.
    echo Fuer besonders gute inhaltliche Zusammenfassungen langer Titel ^(inkl. Abstract^)
    echo nutzt RenamePaper das lokale Modell Qwen3.5-2B ^(~1,3 GB, ohne Ollama^).
    echo   Quelle Engine: https://github.com/ggml-org/llama.cpp/releases ^(MIT, ~25 MB^)
    echo   Quelle Modell: https://huggingface.co/unsloth/Qwen3.5-2B-GGUF ^(Apache-2.0, ~1,3 GB^)
    echo Wenn du ablehnst, nutzt das Tool zunaechst den schnellen Offline-Regelkuerzer
    echo ^(du kannst das Modell spaeter jederzeit in den Einstellungen nachladen oder manuell waehlen^).
    echo.
    if /i not "%CLI_MODE%"=="--no-prompt" (
        call :ask_yes_no "KI-Modell Qwen3.5-2B (~1,3 GB) jetzt herunterladen?"
        if !ANSWER!==1 (
            "%VENV_PYTHON%" "%HELPER%" download-model
        )
    )
)

echo.
echo ====================================================================
echo   Installation erfolgreich abgeschlossen
echo ====================================================================
echo.
echo Du kannst das Tool jederzeit ueber "start.bat" starten.
echo.

if /i "%CLI_MODE%"=="--no-prompt" (
    exit /b 0
)

call :ask_yes_no "Desktop-Verknuepfung fuer RenamePaper erstellen?"
if !ANSWER!==1 (
    call :create_desktop_shortcut
)

echo.
call :ask_yes_no "RenamePaper jetzt starten?"
if !ANSWER!==1 (
    start "" "%VENV_PYTHONW%" -m renamepaper
)
exit /b 0


REM ====================================================================
REM  MODUS 2: BESTEHENDE INSTALLATION ERKANNT -> UPDATE ODER REMOVE
REM ====================================================================
:existing_install_menu
for /f "delims=" %%v in ('"%VENV_PYTHON%" --version 2^>^&1') do set "CUR_VENV_PY=%%v"
echo Bestehende Installation gefunden in: "%VENV_DIR%"
echo   Aktive Python-Version in .venv : !CUR_VENV_PY!
if defined BEST_PY_VER (
    echo   Neueste kompatible System-Py.  : Python !BEST_PY_VER! ^(erlaubt: 3.11 - 3.14^)
)
"%VENV_PYTHON%" "%HELPER%" model-status
echo.

if /i "%CLI_MODE%"=="--check-update" goto :do_update_check_only
if /i "%CLI_MODE%"=="--no-prompt" goto :do_update

echo Was moechtest du tun?
echo   [U] Update  - Prueft, welche Pakete sich konfliktfrei (ohne Verletzung von
echo                 Abhaengigkeiten) aktualisieren lassen, und aktualisiert RenamePaper.
echo   [R] Remove  - Entfernt die virtuelle Umgebung ".venv" (und optional Verknuepfung,
echo                 KI-Modell und Einstellungen) sauber vom System.
echo   [N] Abbrechen
echo.
set "ACTION="
set /p ACTION="Bitte waehlen (update / remove / n) [Enter = update]: "
if not defined ACTION set "ACTION=update"

if /i "!ACTION!"=="u" goto :do_update
if /i "!ACTION!"=="update" goto :do_update
if /i "!ACTION!"=="r" goto :do_remove
if /i "!ACTION!"=="remove" goto :do_remove
if /i "!ACTION!"=="n" goto :cancelled
if /i "!ACTION!"=="abbrechen" goto :cancelled

echo Ungueltige Eingabe "!ACTION!". Abgebrochen.
exit /b 1


REM ====================================================================
REM  UPDATE (konfliktfrei)
REM ====================================================================
:do_update_check_only
"%VENV_PYTHON%" "%HELPER%" check-updates
exit /b 0

:do_update
echo.
echo --- Update-Modus ---
echo Was beim Update gemacht wird:
echo   1. Prueft mit dem pip-Abhaengigkeits-Resolver (Dry-Run), welche Pakete sich
echo      sicher aktualisieren lassen, ohne Abhaengigkeiten zu verletzen.
echo   2. Aktualisiert bei deiner Bestaetigung nur diese konfliktfreien Pakete
echo      sowie das RenamePaper-Paket selbst und prueft die Konsistenz (pip check).
echo   3. Prueft, ob das lokale KI-Modell Qwen3.5-2B vorhanden ist.
echo.

REM Hinweis, falls eine neuere kompatible Python-Version als in .venv vorhanden ist
if defined BEST_PY_VER (
    "%VENV_PYTHON%" "%HELPER%" is-newer !BEST_PY_VER! >nul 2>&1
    if !errorlevel!==0 (
        echo [INFO] Auf deinem System ist eine neuere kompatible Python-Version verfuegbar:
        echo        Aktuell in .venv: !CUR_VENV_PY!   ^|   Neu verfuegbar: Python !BEST_PY_VER!
        if /i not "%CLI_MODE%"=="--no-prompt" (
            call :ask_yes_no "Soll .venv mit der neueren Python-Version !BEST_PY_VER! sauber neu erstellt werden?"
            if !ANSWER!==1 (
                echo Entferne alte .venv ...
                rmdir /s /q "%VENV_DIR%"
                if exist "%VENV_DIR%" (
                    echo [FEHLER] Konnte alte .venv nicht loeschen. Bitte RenamePaper zuerst schliessen.
                    pause
                    exit /b 1
                )
                goto :fresh_install
            )
        )
        echo.
    )
)

"%VENV_PYTHON%" "%HELPER%" check-updates
set "UPD_CODE=!errorlevel!"
echo.

if !UPD_CODE!==10 (
    call :ask_yes_no "Die oben genannten konfliktfreien Paket-Updates jetzt installieren?"
    if !ANSWER!==1 (
        "%VENV_PYTHON%" "%HELPER%" apply-updates
        if !errorlevel! neq 0 (
            if /i not "%CLI_MODE%"=="--no-prompt" pause
            exit /b 1
        )
    ) else (
        echo Paket-Updates uebersprungen.
    )
) else if !UPD_CODE!==0 (
    echo Keine Paket-Updates noetig.
) else (
    echo [WARNUNG] Konnte Updates nicht pruefen ^(evtl. offline^).
)

echo.
echo Aktualisiere RenamePaper-Paketverknuepfung ...
"%VENV_PYTHON%" -m pip install --no-deps -e . --quiet
"%VENV_PYTHON%" -c "import PySide6, pymupdf, requests, renamepaper"
if !errorlevel! neq 0 (
    echo [FEHLER] Selbsttest nach Update fehlgeschlagen.
    if /i not "%CLI_MODE%"=="--no-prompt" pause
    exit /b 1
)
echo [OK] RenamePaper ist aktuell und einsatzbereit.

if /i not "%CLI_MODE%"=="--no-prompt" (
    echo.
    "%VENV_PYTHON%" "%HELPER%" model-status >nul 2>&1
    if !errorlevel! neq 0 (
        call :ask_yes_no "Das lokale KI-Modell Qwen3.5-2B (~1,3 GB) fehlt noch. Jetzt herunterladen?"
        if !ANSWER!==1 (
            "%VENV_PYTHON%" "%HELPER%" download-model
        )
    )
    echo.
    call :ask_yes_no "RenamePaper jetzt starten?"
    if !ANSWER!==1 (
        start "" "%VENV_PYTHONW%" -m renamepaper
    )
)
exit /b 0


REM ====================================================================
REM  REMOVE (Deinstallation)
REM ====================================================================
:do_remove
echo.
echo --- Deinstallation (Remove) ---
echo Was beim Entfernen gemacht wird:
echo   1. Loescht die virtuelle Umgebung ".venv" vollstaendig aus diesem Ordner.
echo   2. Entfernt die Desktop-Verknuepfung "RenamePaper.lnk" (falls vorhanden).
echo   3. Fragt danach separat, ob auch Einstellungen ^& KI-Modell in
echo      "%APPDATA_RP%" geloescht werden sollen.
echo   Hinweis: Deine PDF-Dateien und der Quellcode bleiben unberuehrt.
echo.

call :ask_yes_no "Virtuelle Umgebung (.venv) jetzt wirklich entfernen?"
if !ANSWER!==0 (
    echo.
    echo Deinstallation abgebrochen.
    exit /b 0
)

echo.
echo Entferne ".venv" ...
rmdir /s /q "%VENV_DIR%"
if exist "%VENV_DIR%" (
    echo [FEHLER] ".venv" konnte nicht vollstaendig geloescht werden.
    echo          Bitte schliesse zuerst alle laufenden RenamePaper-Fenster und versuche es erneut.
    pause
    exit /b 1
)
echo [OK] Virtuelle Umgebung ".venv" entfernt.

REM Desktop-Verknuepfung entfernen falls vorhanden
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$p = Join-Path ([Environment]::GetFolderPath('Desktop')) 'RenamePaper.lnk'; if (Test-Path $p) { Remove-Item -Force $p; Write-Output '[OK] Desktop-Verknuepfung entfernt.' }"

REM Optional: Einstellungen & KI-Modell loeschen (Standard: Nein zum Schutz des Downloads)
if exist "%APPDATA_RP%" (
    echo.
    echo Im Ordner "%APPDATA_RP%" liegen gespeicherte Einstellungen,
    echo eigene Journal-Kuerzel und ggf. das heruntergeladene KI-Modell ^(~1,3 GB^).
    set "DEL_DATA="
    set /p DEL_DATA="Diesen Ordner ebenfalls loeschen? [y/N] (Enter = Nein): "
    if /i "!DEL_DATA!"=="y" (
        rmdir /s /q "%APPDATA_RP%"
        echo [OK] "%APPDATA_RP%" geloescht.
    ) else if /i "!DEL_DATA!"=="j" (
        rmdir /s /q "%APPDATA_RP%"
        echo [OK] "%APPDATA_RP%" geloescht.
    ) else (
        echo [INFO] Einstellungen und KI-Modell wurden behalten.
    )
)

echo.
echo ====================================================================
echo   Deinstallation abgeschlossen
echo ====================================================================
echo.
if /i not "%CLI_MODE%"=="--no-prompt" pause
exit /b 0


:cancelled
echo.
echo Vorgang abgebrochen.
exit /b 0


REM ====================================================================
REM  HILFSFUNKTIONEN
REM ====================================================================

:ask_yes_no
REM Verwendung: call :ask_yes_no "Fragetext?" -> setzt ANSWER=1 (Ja) oder ANSWER=0 (Nein)
if /i "%CLI_MODE%"=="--no-prompt" (
    set "ANSWER=1"
    exit /b 0
)
set "_PROMPT=%~1"
set "_RESP="
set /p _RESP="!_PROMPT! [Y/n] (Enter = Ja): "
if not defined _RESP (
    set "ANSWER=1"
    exit /b 0
)
if /i "!_RESP!"=="y" set "ANSWER=1" & exit /b 0
if /i "!_RESP!"=="yes" set "ANSWER=1" & exit /b 0
if /i "!_RESP!"=="j" set "ANSWER=1" & exit /b 0
if /i "!_RESP!"=="ja" set "ANSWER=1" & exit /b 0
if /i "!_RESP!"=="n" set "ANSWER=0" & exit /b 0
if /i "!_RESP!"=="no" set "ANSWER=0" & exit /b 0
if /i "!_RESP!"=="nein" set "ANSWER=0" & exit /b 0
echo Bitte Y (oder Enter) fuer Ja oder n fuer Nein eingeben.
goto :ask_yes_no


:create_desktop_shortcut
set "RP_SC_TARGET=%VENV_PYTHONW%"
set "RP_SC_WORKDIR=%~dp0"
set "RP_SC_ICON=%~dp0src\renamepaper\gui\app_icon.ico"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$WshShell = New-Object -ComObject WScript.Shell; " ^
    "$Desktop = [Environment]::GetFolderPath('Desktop'); " ^
    "$Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop 'RenamePaper.lnk')); " ^
    "$Shortcut.TargetPath = $env:RP_SC_TARGET; " ^
    "$Shortcut.Arguments = '-m renamepaper'; " ^
    "$Shortcut.WorkingDirectory = $env:RP_SC_WORKDIR; " ^
    "if (Test-Path $env:RP_SC_ICON) { $Shortcut.IconLocation = ($env:RP_SC_ICON + ',0') }; " ^
    "$Shortcut.Description = 'RenamePaper - PDF Paper Umbenennen'; " ^
    "$Shortcut.Save()"
if !errorlevel!==0 (
    echo [OK] Desktop-Verknuepfung "RenamePaper" erstellt.
) else (
    echo [WARNUNG] Desktop-Verknuepfung konnte nicht erstellt werden.
)
exit /b 0


:find_newest_python
REM Sucht die neueste installierte Python-Version im kompatiblen Bereich 3.11 - 3.14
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

REM 2) Alle python.exe im PATH
for /f "delims=" %%P in ('where python 2^>nul') do (
    call :probe_py_exe "%%P"
)

REM 3) Typische Windows-Installationsorte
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
