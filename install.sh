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
echo "  ReNamePaper - Local Installer / Updater / Uninstaller (Linux)"
echo "===================================================================="
echo ""

ask_yes_no() {
    local prompt="$1"
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 0
    fi
    local resp=""
    while true; do
        read -r -p "$prompt [Y/n] (Enter = Yes): " resp || resp="n"
        resp="${resp,,}"
        if [[ -z "$resp" || "$resp" == "y" || "$resp" == "yes" ]]; then
            return 0
        elif [[ "$resp" == "n" || "$resp" == "no" ]]; then
            return 1
        fi
        echo "Please enter Y (or press Enter) for Yes, or n for No."
    done
}

ask_no_default() {
    local prompt="$1"
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 1
    fi
    local resp=""
    read -r -p "$prompt [y/N] (Enter = No): " resp || resp="n"
    resp="${resp,,}"
    [[ "$resp" == "y" || "$resp" == "yes" ]]
}

choose_and_download_ai_model() {
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 0
    fi
    echo ""
    echo "For high-quality semantic summaries of long titles (including abstract)"
    echo "and metadata fallback, ReNamePaper can download a local Qwen3.5 model (no Ollama):"
    echo "  [1] Qwen3.5-2B (Default)  - ~1.3 GB download, ~2 GB RAM, fast (Recommended)"
    echo "  [2] Qwen3.5-4B (Optional) - ~2.6 GB download, ~4-5 GB RAM, ~2x slower, higher accuracy"
    echo "  [N] Skip                  - Use fast 0 MB offline rule-based shortener instead"
    echo ""
    echo "  Engine source: https://github.com/ggml-org/llama.cpp/releases (MIT, ~25 MB)"
    echo "  Model sources: https://huggingface.co/unsloth/Qwen3.5-2B-GGUF (Apache-2.0)"
    echo "                 https://huggingface.co/unsloth/Qwen3.5-4B-GGUF (Apache-2.0)"
    echo "  (You can download, switch, or delete models anytime later in Settings.)"
    echo ""
    local mresp=""
    while true; do
        read -r -p "Choose AI model [1 = 2B / 2 = 4B / n = skip] (Enter = 1): " mresp || mresp="n"
        mresp="${mresp,,}"
        case "$mresp" in
            ""|1|2b|y|yes)
                "$VENV_PYTHON" "$HELPER" download-model qwen3.5-2b || true
                return 0
                ;;
            2|4b)
                echo "[NOTE] Qwen3.5-4B uses ~4-5 GB RAM during analysis and unloads automatically after 60 s idle."
                "$VENV_PYTHON" "$HELPER" download-model qwen3.5-4b || true
                return 0
                ;;
            n|no|skip)
                echo "[INFO] Skipped AI model download (offline rule-based shortener active)."
                return 0
                ;;
            *)
                echo "Please enter 1 (or Enter) for Qwen3.5-2B, 2 for Qwen3.5-4B, or n to skip."
                ;;
        esac
    done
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
        echo "[ERROR] The detected Python ($py_ver) is missing the venv/ensurepip module."
        echo "        On Debian/Ubuntu, install it with:"
        echo "          sudo apt update && sudo apt install python${minor}-venv"
        echo "        On Fedora: sudo dnf install python3"
        echo "        On Arch:   sudo pacman -S python"
        return 1
    fi
    return 0
}

check_qt_linux_hint() {
    # Non-blocking hint for typical Qt6 X11 runtime libraries (e.g. libxcb-cursor0 on Debian/Ubuntu)
    if command -v ldconfig >/dev/null 2>&1; then
        if ! ldconfig -p 2>/dev/null | grep -q "libxcb-cursor\.so\.0"; then
            echo ""
            echo "[NOTE] On X11 systems, Qt6 (PySide6) may require libxcb-cursor0."
            echo "       If the window fails to open, install:"
            echo "         Debian/Ubuntu: sudo apt install libxcb-cursor0 libegl1"
            echo "         Fedora:        sudo dnf install xcb-util-cursor mesa-libEGL"
            echo "         Arch:          sudo pacman -S xcb-util-cursor"
        fi
    fi
}

create_desktop_entry() {
    mkdir -p "$(dirname "$DESKTOP_APP_FILE")"
    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true

    cat > "$DESKTOP_APP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=ReNamePaper
Comment=Automatically rename scientific PDF papers and books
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
    echo "[OK] Application menu entry created: $DESKTOP_APP_FILE"
    echo "     (You can now right-click PDFs and choose 'Open with ReNamePaper'.)"

    if [[ -d "$HOME/Desktop" ]] && [[ "$CLI_MODE" != "--no-prompt" ]]; then
        if ask_yes_no "Also create a shortcut on your Desktop ($HOME/Desktop)?"; then
            cp "$DESKTOP_APP_FILE" "$DESKTOP_SHORTCUT_FILE"
            chmod +x "$DESKTOP_SHORTCUT_FILE"
            echo "[OK] Desktop shortcut created: $DESKTOP_SHORTCUT_FILE"
        fi
    fi
}

do_fresh_install() {
    if [[ -z "$BEST_PY_EXE" ]]; then
        echo "[ERROR] No compatible Python version found on this system."
        echo "        Required: Python 3.11 to 3.14 (for PyMuPDF / PySide6)."
        echo ""
        echo "Please install e.g. Python 3.13 or 3.12 via your package manager:"
        echo "  Ubuntu/Debian: sudo apt install python3 python3-venv"
        echo "  Fedora:        sudo dnf install python3"
        echo "  Arch:          sudo pacman -S python"
        exit 1
    fi

    echo "[OK] Newest compatible Python found on this system:"
    echo "     Python $BEST_PY_VER  ($BEST_PY_EXE)"
    echo "     (Compatible range for all packages: Python 3.11 - 3.14)"
    echo ""
    echo "What this installer will do:"
    echo "  1. Create an isolated virtual environment (.venv) using Python $BEST_PY_VER in:"
    echo "     \"$VENV_DIR\""
    echo "     (venv links to your base Python interpreter and isolates all packages)"
    echo "  2. Install ReNamePaper and all required packages ONLY inside \".venv\":"
    echo "     - PySide6-Essentials  (Desktop GUI)"
    echo "     - PyMuPDF             (Local PDF text & abstract extraction)"
    echo "     - requests            (Crossref DOI lookup & local AI connector)"
    echo "  3. Verify package dependencies (pip check) and run a self-test."
    echo "  4. Optional: Download the official llama.cpp engine (~25 MB) + local AI model:"
    echo "     - Qwen3.5-2B (~1.3 GB, ~2 GB RAM, fast - Default)"
    echo "     - Qwen3.5-4B (~2.6 GB, ~4-5 GB RAM, ~2x slower, higher accuracy - Optional)"
    echo "     for semantic title/abstract summarization and metadata fallback (no Ollama)."
    echo "  5. Optional: Create an application menu / Desktop launcher (.desktop)."
    echo ""
    echo "Note: Your system-wide Python packages will NOT be modified."
    echo ""

    if ! ask_yes_no "Start installation now?"; then
        echo ""
        echo "Installation cancelled."
        exit 0
    fi

    check_venv_support "$BEST_PY_EXE" "$BEST_PY_VER"

    echo ""
    echo "[1/4] Creating virtual environment (.venv) with Python $BEST_PY_VER ..."
    "$BEST_PY_EXE" -m venv "$VENV_DIR"
    echo "[OK] Virtual environment created."

    echo ""
    echo "[2/4] Updating pip inside \".venv\" ..."
    "$VENV_PYTHON" -m pip install --upgrade pip --quiet || echo "[WARNING] pip upgrade failed, continuing anyway..."

    echo ""
    echo "[3/4] Installing packages from requirements.txt ..."
    "$VENV_PYTHON" -m pip install -r requirements.txt
    "$VENV_PYTHON" -m pip install --no-deps -e .

    echo ""
    echo "[4/4] Checking dependencies & running self-test ..."
    "$VENV_PYTHON" -m pip check || echo "[WARNING] pip check reported notices (see above)."
    "$VENV_PYTHON" -c "import PySide6, pymupdf, requests, renamepaper"
    echo "[OK] All modules loaded and ready."

    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true
    check_qt_linux_hint

    echo ""
    if ! "$VENV_PYTHON" "$HELPER" model-status; then
        choose_and_download_ai_model
    fi

    echo ""
    echo "===================================================================="
    echo "  Installation complete"
    echo "===================================================================="
    echo ""
    echo "You can launch ReNamePaper anytime via \"./start.sh\"."
    echo ""

    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        exit 0
    fi

    if ask_yes_no "Create an application menu entry (.desktop) for ReNamePaper?"; then
        create_desktop_entry
    fi

    echo ""
    if ask_yes_no "Launch ReNamePaper now?"; then
        nohup "$SCRIPT_DIR/start.sh" >/dev/null 2>&1 &
    fi
}

do_update() {
    local cur_venv_py="$1"
    echo ""
    echo "--- Update Mode ---"
    echo "What this update will do:"
    echo "  1. Uses pip's dependency resolver (dry-run) to check which packages can be"
    echo "     upgraded safely without violating dependency constraints."
    echo "  2. After your confirmation, upgrades only those conflict-free packages,"
    echo "     refreshes ReNamePaper itself, and verifies consistency (pip check)."
    echo "  3. Checks whether a local Qwen3.5 AI model (2B or optional 4B) is installed."
    echo ""

    if [[ -n "$BEST_PY_VER" ]]; then
        if "$VENV_PYTHON" "$HELPER" is-newer "$BEST_PY_VER" >/dev/null 2>&1; then
            echo "[INFO] A newer compatible Python version is available on your system:"
            echo "       Current in .venv: $cur_venv_py   |   Available: Python $BEST_PY_VER"
            if [[ "$CLI_MODE" != "--no-prompt" ]] && ask_yes_no "Recreate .venv cleanly using Python $BEST_PY_VER?"; then
                echo "Removing old .venv ..."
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
        if ask_yes_no "Install the conflict-free package updates listed above now?"; then
            "$VENV_PYTHON" "$HELPER" apply-updates
        else
            echo "Package updates skipped."
        fi
    elif [[ "$upd_code" -eq 0 ]]; then
        echo "No package updates needed."
    else
        echo "[WARNING] Could not check for updates (possibly offline)."
    fi

    echo ""
    echo "Refreshing ReNamePaper package installation ..."
    "$VENV_PYTHON" -m pip install --no-deps -e . --quiet
    "$VENV_PYTHON" -c "import PySide6, pymupdf, requests, renamepaper"
    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true
    echo "[OK] ReNamePaper is up to date and ready."

    if [[ "$CLI_MODE" != "--no-prompt" ]]; then
        echo ""
        if ! "$VENV_PYTHON" "$HELPER" model-status >/dev/null 2>&1; then
            choose_and_download_ai_model
        fi
        echo ""
        if ask_yes_no "Launch ReNamePaper now?"; then
            nohup "$SCRIPT_DIR/start.sh" >/dev/null 2>&1 &
        fi
    fi
}

do_remove() {
    echo ""
    echo "--- Uninstall (Remove) ---"
    echo "What this will do:"
    echo "  1. Completely remove the virtual environment \".venv\" from this folder."
    echo "  2. Remove the menu/Desktop launcher (.desktop), if present."
    echo "  3. Ask separately whether to delete saved settings & local AI model in:"
    echo "     \"$DATA_DIR\""
    echo "  Note: Your PDF files and source code will NOT be touched."
    echo ""

    if ! ask_yes_no "Really remove the virtual environment (.venv) now?"; then
        echo ""
        echo "Uninstallation cancelled."
        exit 0
    fi

    echo ""
    echo "Removing \".venv\" ..."
    rm -rf "$VENV_DIR"
    echo "[OK] Virtual environment \".venv\" removed."

    if [[ -f "$DESKTOP_APP_FILE" ]]; then
        rm -f "$DESKTOP_APP_FILE"
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$(dirname "$DESKTOP_APP_FILE")" >/dev/null 2>&1 || true
        fi
        echo "[OK] Application menu entry removed."
    fi

    if [[ -f "$DESKTOP_SHORTCUT_FILE" ]]; then
        rm -f "$DESKTOP_SHORTCUT_FILE"
        echo "[OK] Desktop shortcut removed."
    fi

    if [[ -d "$DATA_DIR" ]]; then
        echo ""
        echo "The folder \"$DATA_DIR\" contains saved settings,"
        echo "custom journal abbreviations, and any downloaded AI model (~1.3 - 2.6 GB)."
        if ask_no_default "Delete this folder as well?"; then
            rm -rf "$DATA_DIR"
            echo "[OK] \"$DATA_DIR\" deleted."
        else
            echo "[INFO] Settings and AI model were kept."
        fi
    fi

    echo ""
    echo "===================================================================="
    echo "  Uninstallation complete"
    echo "===================================================================="
}

# --- Main flow ---
find_newest_python

if [[ -x "$VENV_PYTHON" ]]; then
    CUR_VENV_PY="$("$VENV_PYTHON" --version 2>&1)"
    echo "Existing installation found in: \"$VENV_DIR\""
    echo "  Active Python in .venv       : $CUR_VENV_PY"
    if [[ -n "$BEST_PY_VER" ]]; then
        echo "  Newest compatible system Py. : Python $BEST_PY_VER (supported: 3.11 - 3.14)"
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

    echo "What would you like to do?"
    echo "  [U] Update  - Checks which packages can be updated safely without breaking"
    echo "                dependencies, and updates ReNamePaper."
    echo "  [R] Remove  - Cleanly removes \".venv\" (and optionally launcher, AI model,"
    echo "                and settings) from your system."
    echo "  [N] Cancel"
    echo ""
    ACTION=""
    read -r -p "Choose an option (update / remove / n) [Enter = update]: " ACTION || ACTION="n"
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
        n|cancel)
            echo ""
            echo "Operation cancelled."
            ;;
        *)
            echo "Invalid choice \"$ACTION\". Cancelled."
            exit 1
            ;;
    esac
else
    do_fresh_install
fi
