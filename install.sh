#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

CLI_MODE="${1:-}"
VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
HELPER="$SCRIPT_DIR/scripts/installer_helper.py"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/renamepaper"
DESKTOP_APP_FILE="${XDG_DATA_HOME:-$HOME/.local/share}/applications/renamepaper.desktop"
DESKTOP_SHORTCUT_FILE="$HOME/Desktop/renamepaper.desktop"

BEST_PY_VER=""
BEST_PY_EXE=""
BEST_PY_SCORE=0

echo "===================================================================="
echo "  RenamePaper - Lokaler Installer / Updater / Deinstaller (Linux)"
echo "===================================================================="
echo ""

ask_yes_no() {
    local prompt="$1"
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 0
    fi
    local resp=""
    while true; do
        read -r -p "$prompt [Y/n] (Enter = Ja): " resp || resp="n"
        resp="${resp,,}"
        if [[ -z "$resp" || "$resp" == "y" || "$resp" == "yes" || "$resp" == "j" || "$resp" == "ja" ]]; then
            return 0
        elif [[ "$resp" == "n" || "$resp" == "no" || "$resp" == "nein" ]]; then
            return 1
        fi
        echo "Bitte Y (oder Enter) fuer Ja oder n fuer Nein eingeben."
    done
}

ask_no_default() {
    local prompt="$1"
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 1
    fi
    local resp=""
    read -r -p "$prompt [y/N] (Enter = Nein): " resp || resp="n"
    resp="${resp,,}"
    [[ "$resp" == "y" || "$resp" == "yes" || "$resp" == "j" || "$resp" == "ja" ]]
}

probe_python_exe() {
    local cand="$1"
    [[ -x "$cand" ]] || return 0
    local out=""
    if out="$("$cand" "$HELPER" probe-python 2>/dev/null)"; then
        local score ver exe
        IFS=';' read -r score ver exe <<< "$out"
        if [[ -n "$score" && "$score" =~ ^[0-9]+$ ]]; then
            if (( score > BEST_PY_SCORE )); then
                BEST_PY_SCORE="$score"
                BEST_PY_VER="$ver"
                BEST_PY_EXE="$exe"
            fi
        fi
    fi
}

find_newest_python() {
    BEST_PY_VER=""
    BEST_PY_EXE=""
    BEST_PY_SCORE=0

    local candidates=()
    local name
    for name in python3.14 python3.13 python3.12 python3.11 python3 python; do
        local resolved=""
        resolved="$(command -v "$name" 2>/dev/null || true)"
        if [[ -n "$resolved" ]]; then
            candidates+=("$resolved")
        fi
    done

    local path
    for path in \
        /usr/bin/python3.14 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11 \
        /usr/local/bin/python3.14 /usr/local/bin/python3.13 /usr/local/bin/python3.12 /usr/local/bin/python3.11 \
        "$HOME/.local/bin/python3.14" "$HOME/.local/bin/python3.13" "$HOME/.local/bin/python3.12" "$HOME/.local/bin/python3.11" \
        "$HOME/miniconda3/bin/python" "$HOME/anaconda3/bin/python" "$HOME/.pyenv/shims/python3"; do
        if [[ -x "$path" ]]; then
            candidates+=("$path")
        fi
    done

    local seen=""
    local c
    for c in "${candidates[@]}"; do
        local real=""
        real="$(readlink -f "$c" 2>/dev/null || echo "$c")"
        if [[ ":$seen:" == *":$real:"* ]]; then
            continue
        fi
        seen="$seen:$real"
        probe_python_exe "$c"
    done
}

check_venv_support() {
    local py_exe="$1"
    local py_ver="$2"
    local minor="${py_ver%.*}"
    if ! "$py_exe" -c "import venv, ensurepip" >/dev/null 2>&1; then
        echo "[FEHLER] Dem gefundenen Python ($py_ver) fehlt das venv/ensurepip-Modul."
        echo "         Unter Debian/Ubuntu installiere es einfach mit:"
        echo "           sudo apt update && sudo apt install python${minor}-venv"
        echo "         Unter Fedora: sudo dnf install python3"
        echo "         Unter Arch:   sudo pacman -S python"
        return 1
    fi
    return 0
}

check_qt_linux_hint() {
    # Prueft unverbindlich typische Qt6-X11-Bibliotheken (z.B. libxcb-cursor0 auf Debian/Ubuntu)
    if command -v ldconfig >/dev/null 2>&1; then
        if ! ldconfig -p 2>/dev/null | grep -q "libxcb-cursor\.so\.0"; then
            echo ""
            echo "[HINWEIS] Auf X11-Systemen benoetigt Qt6 (PySide6) ggf. libxcb-cursor0."
            echo "          Falls das Fenster beim Start nicht erscheint, installiere:"
            echo "            Debian/Ubuntu: sudo apt install libxcb-cursor0 libegl1"
            echo "            Fedora:        sudo dnf install xcb-util-cursor mesa-libEGL"
            echo "            Arch:          sudo pacman -S xcb-util-cursor"
        fi
    fi
}

create_desktop_entry() {
    mkdir -p "$(dirname "$DESKTOP_APP_FILE")"
    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true

    cat > "$DESKTOP_APP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=RenamePaper
Comment=Wissenschaftliche PDF-Paper automatisch umbenennen
Exec="$SCRIPT_DIR/start.sh" %F
Path=$SCRIPT_DIR
Terminal=false
Categories=Utility;Office;Science;
MimeType=application/pdf;
Icon=$SCRIPT_DIR/src/renamepaper/gui/app_icon.svg
StartupNotify=true
EOF
    chmod +x "$DESKTOP_APP_FILE"
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$(dirname "$DESKTOP_APP_FILE")" >/dev/null 2>&1 || true
    fi
    echo "[OK] Anwendungsmenue-Starter erstellt: $DESKTOP_APP_FILE"
    echo "     (Du kannst jetzt auch per Rechtsklick auf PDFs 'Mit RenamePaper oeffnen' waehlen.)"

    if [[ -d "$HOME/Desktop" ]] && [[ "$CLI_MODE" != "--no-prompt" ]]; then
        if ask_yes_no "Zusaetzlich eine Verknuepfung auf dem Desktop ($HOME/Desktop) anlegen?"; then
            cp "$DESKTOP_APP_FILE" "$DESKTOP_SHORTCUT_FILE"
            chmod +x "$DESKTOP_SHORTCUT_FILE"
            echo "[OK] Desktop-Verknuepfung erstellt: $DESKTOP_SHORTCUT_FILE"
        fi
    fi
}

do_fresh_install() {
    if [[ -z "$BEST_PY_EXE" ]]; then
        echo "[FEHLER] Keine kompatible Python-Version gefunden."
        echo "         Benoetigt wird Python 3.11 bis 3.14 (wegen PyMuPDF/PySide6)."
        echo ""
        echo "Installiere z. B. Python 3.13 oder 3.12 ueber deinen Paketmanager:"
        echo "  Ubuntu/Debian: sudo apt install python3 python3-venv"
        echo "  Fedora:        sudo dnf install python3"
        echo "  Arch:          sudo pacman -S python"
        exit 1
    fi

    echo "[OK] Neueste kompatible Python-Version auf diesem System:"
    echo "     Python $BEST_PY_VER  ($BEST_PY_EXE)"
    echo "     (Kompatibler Bereich aller Pakete: Python 3.11 - 3.14)"
    echo ""
    echo "Was bei der Installation gemacht wird:"
    echo "  1. Erstellt eine saubere, isolierte virtuelle Umgebung (venv) in:"
    echo "     \"$VENV_DIR\""
    echo "  2. Installiert RenamePaper und alle benoetigten Pakete NUR in \".venv\":"
    echo "     - PySide6-Essentials  (Desktop-Oberflaeche)"
    echo "     - PyMuPDF             (lokales Auslesen von PDF-Text & Abstract)"
    echo "     - requests            (Crossref DOI-Abfrage & lokaler KI-Connector)"
    echo "  3. Prueft alle Abhaengigkeiten (pip check) und fuehrt einen Selbsttest aus."
    echo "  4. Optional: Laedt die offizielle llama.cpp-Engine (~25 MB) + Qwen3.5-2B (~1,3 GB)"
    echo "     fuer inhaltliche Titel-Zusammenfassungen herunter (ohne Ollama)."
    echo "  5. Optional: Erstellt einen Menue-/Desktop-Starter (.desktop) fuer RenamePaper."
    echo ""
    echo "Hinweis: Systemweite Python-Pakete werden NICHT veraendert."
    echo ""

    if ! ask_yes_no "Installation jetzt starten?"; then
        echo ""
        echo "Installation wurde abgebrochen."
        exit 0
    fi

    check_venv_support "$BEST_PY_EXE" "$BEST_PY_VER"

    echo ""
    echo "[1/4] Erstelle virtuelle Umgebung (.venv) mit Python $BEST_PY_VER ..."
    "$BEST_PY_EXE" -m venv "$VENV_DIR"
    echo "[OK] Virtuelle Umgebung erstellt."

    echo ""
    echo "[2/4] Aktualisiere pip in \".venv\" ..."
    "$VENV_PYTHON" -m pip install --upgrade pip --quiet || echo "[WARNUNG] pip-Upgrade fehlgeschlagen, fahre trotzdem fort..."

    echo ""
    echo "[3/4] Installiere Pakete aus requirements.txt ..."
    "$VENV_PYTHON" -m pip install -r requirements.txt
    "$VENV_PYTHON" -m pip install --no-deps -e .

    echo ""
    echo "[4/4] Pruefe Abhaengigkeiten & fuehre Selbsttest aus ..."
    "$VENV_PYTHON" -m pip check || echo "[WARNUNG] pip check hat Hinweise gemeldet (siehe oben)."
    "$VENV_PYTHON" -c "import PySide6, pymupdf, requests, renamepaper"
    echo "[OK] Alle Module geladen und einsatzbereit."

    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true
    check_qt_linux_hint

    echo ""
    if ! "$VENV_PYTHON" "$HELPER" model-status; then
        echo ""
        echo "Fuer besonders gute inhaltliche Zusammenfassungen langer Titel (inkl. Abstract)"
        echo "nutzt RenamePaper das lokale Modell Qwen3.5-2B (~1,3 GB, ohne Ollama)."
        echo "  Quelle Engine: https://github.com/ggml-org/llama.cpp/releases (MIT, ~25 MB)"
        echo "  Quelle Modell: https://huggingface.co/unsloth/Qwen3.5-2B-GGUF (Apache-2.0, ~1,3 GB)"
        echo "Wenn du ablehnst, nutzt das Tool zunaechst den schnellen Offline-Regelkuerzer"
        echo "(du kannst das Modell spaeter jederzeit in den Einstellungen nachladen oder manuell waehlen)."
        echo ""
        if [[ "$CLI_MODE" != "--no-prompt" ]] && ask_yes_no "KI-Modell Qwen3.5-2B (~1,3 GB) jetzt herunterladen?"; then
            "$VENV_PYTHON" "$HELPER" download-model || true
        fi
    fi

    echo ""
    echo "===================================================================="
    echo "  Installation erfolgreich abgeschlossen"
    echo "===================================================================="
    echo ""
    echo "Du kannst das Tool jederzeit ueber \"./start.sh\" starten."
    echo ""

    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        exit 0
    fi

    if ask_yes_no "Anwendungsmenue-Starter (.desktop) fuer RenamePaper erstellen?"; then
        create_desktop_entry
    fi

    echo ""
    if ask_yes_no "RenamePaper jetzt starten?"; then
        nohup "$SCRIPT_DIR/start.sh" >/dev/null 2>&1 &
    fi
}

do_update() {
    local cur_venv_py="$1"
    echo ""
    echo "--- Update-Modus ---"
    echo "Was beim Update gemacht wird:"
    echo "  1. Prueft mit dem pip-Abhaengigkeits-Resolver (Dry-Run), welche Pakete sich"
    echo "     sicher aktualisieren lassen, ohne Abhaengigkeiten zu verletzen."
    echo "  2. Aktualisiert bei deiner Bestaetigung nur diese konfliktfreien Pakete"
    echo "     sowie das RenamePaper-Paket selbst und prueft die Konsistenz (pip check)."
    echo "  3. Prueft, ob das lokale KI-Modell Qwen3.5-2B vorhanden ist."
    echo ""

    if [[ -n "$BEST_PY_VER" ]]; then
        if "$VENV_PYTHON" "$HELPER" is-newer "$BEST_PY_VER" >/dev/null 2>&1; then
            echo "[INFO] Auf deinem System ist eine neuere kompatible Python-Version verfuegbar:"
            echo "       Aktuell in .venv: $cur_venv_py   |   Neu verfuegbar: Python $BEST_PY_VER"
            if [[ "$CLI_MODE" != "--no-prompt" ]] && ask_yes_no "Soll .venv mit der neueren Python-Version $BEST_PY_VER sauber neu erstellt werden?"; then
                echo "Entferne alte .venv ..."
                rm -rf "$VENV_DIR"
                do_fresh_install
                return
            fi
            echo ""
        fi
    fi

    local upd_code=0
    "$VENV_PYTHON" "$HELPER" check-updates || upd_code=$?
    echo ""

    if [[ "$upd_code" -eq 10 ]]; then
        if ask_yes_no "Die oben genannten konfliktfreien Paket-Updates jetzt installieren?"; then
            "$VENV_PYTHON" "$HELPER" apply-updates
        else
            echo "Paket-Updates uebersprungen."
        fi
    elif [[ "$upd_code" -eq 0 ]]; then
        echo "Keine Paket-Updates noetig."
    else
        echo "[WARNUNG] Konnte Updates nicht pruefen (evtl. offline)."
    fi

    echo ""
    echo "Aktualisiere RenamePaper-Paketverknuepfung ..."
    "$VENV_PYTHON" -m pip install --no-deps -e . --quiet
    "$VENV_PYTHON" -c "import PySide6, pymupdf, requests, renamepaper"
    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true
    echo "[OK] RenamePaper ist aktuell und einsatzbereit."

    if [[ "$CLI_MODE" != "--no-prompt" ]]; then
        echo ""
        if ! "$VENV_PYTHON" "$HELPER" model-status >/dev/null 2>&1; then
            if ask_yes_no "Das lokale KI-Modell Qwen3.5-2B (~1,3 GB) fehlt noch. Jetzt herunterladen?"; then
                "$VENV_PYTHON" "$HELPER" download-model || true
            fi
        fi
        echo ""
        if ask_yes_no "RenamePaper jetzt starten?"; then
            nohup "$SCRIPT_DIR/start.sh" >/dev/null 2>&1 &
        fi
    fi
}

do_remove() {
    echo ""
    echo "--- Deinstallation (Remove) ---"
    echo "Was beim Entfernen gemacht wird:"
    echo "  1. Loescht die virtuelle Umgebung \".venv\" vollstaendig aus diesem Ordner."
    echo "  2. Entfernt den Menue-/Desktop-Starter (.desktop), falls vorhanden."
    echo "  3. Fragt danach separat, ob auch Einstellungen & KI-Modell in"
    echo "     \"$DATA_DIR\" geloescht werden sollen."
    echo "  Hinweis: Deine PDF-Dateien und der Quellcode bleiben unberuehrt."
    echo ""

    if ! ask_yes_no "Virtuelle Umgebung (.venv) jetzt wirklich entfernen?"; then
        echo ""
        echo "Deinstallation abgebrochen."
        exit 0
    fi

    echo ""
    echo "Entferne \".venv\" ..."
    rm -rf "$VENV_DIR"
    echo "[OK] Virtuelle Umgebung \".venv\" entfernt."

    if [[ -f "$DESKTOP_APP_FILE" ]]; then
        rm -f "$DESKTOP_APP_FILE"
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$(dirname "$DESKTOP_APP_FILE")" >/dev/null 2>&1 || true
        fi
        echo "[OK] Anwendungsmenue-Starter entfernt."
    fi

    if [[ -f "$DESKTOP_SHORTCUT_FILE" ]]; then
        rm -f "$DESKTOP_SHORTCUT_FILE"
        echo "[OK] Desktop-Verknuepfung entfernt."
    fi

    if [[ -d "$DATA_DIR" ]]; then
        echo ""
        echo "Im Ordner \"$DATA_DIR\" liegen gespeicherte Einstellungen,"
        echo "eigene Journal-Kuerzel und ggf. das heruntergeladene KI-Modell (~1,3 GB)."
        if ask_no_default "Diesen Ordner ebenfalls loeschen?"; then
            rm -rf "$DATA_DIR"
            echo "[OK] \"$DATA_DIR\" geloescht."
        else
            echo "[INFO] Einstellungen und KI-Modell wurden behalten."
        fi
    fi

    echo ""
    echo "===================================================================="
    echo "  Deinstallation abgeschlossen"
    echo "===================================================================="
}

# --- Hauptablauf ---
find_newest_python

if [[ -x "$VENV_PYTHON" ]]; then
    CUR_VENV_PY="$("$VENV_PYTHON" --version 2>&1)"
    echo "Bestehende Installation gefunden in: \"$VENV_DIR\""
    echo "  Aktive Python-Version in .venv : $CUR_VENV_PY"
    if [[ -n "$BEST_PY_VER" ]]; then
        echo "  Neueste kompatible System-Py.  : Python $BEST_PY_VER (erlaubt: 3.11 - 3.14)"
    fi
    "$VENV_PYTHON" "$HELPER" model-status || true
    echo ""

    if [[ "$CLI_MODE" == "--check-update" ]]; then
        "$VENV_PYTHON" "$HELPER" check-updates || true
        exit 0
    fi
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        do_update "$CUR_VENV_PY"
        exit 0
    fi

    echo "Was moechtest du tun?"
    echo "  [U] Update  - Prueft, welche Pakete sich konfliktfrei (ohne Verletzung von"
    echo "                Abhaengigkeiten) aktualisieren lassen, und aktualisiert RenamePaper."
    echo "  [R] Remove  - Entfernt die virtuelle Umgebung \".venv\" (und optional Starter,"
    echo "                KI-Modell und Einstellungen) sauber vom System."
    echo "  [N] Abbrechen"
    echo ""
    ACTION=""
    read -r -p "Bitte waehlen (update / remove / n) [Enter = update]: " ACTION || ACTION="n"
    ACTION="${ACTION,,}"
    if [[ -z "$ACTION" ]]; then
        ACTION="update"
    fi

    case "$ACTION" in
        u|update)
            do_update "$CUR_VENV_PY"
            ;;
        r|remove)
            do_remove
            ;;
        n|abbrechen)
            echo ""
            echo "Vorgang abgebrochen."
            ;;
        *)
            echo "Ungueltige Eingabe \"$ACTION\". Abgebrochen."
            exit 1
            ;;
    esac
else
    do_fresh_install
fi
