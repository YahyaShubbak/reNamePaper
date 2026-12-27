#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

OS_NAME="$(uname -s)"
IS_MACOS=0
if [[ "$OS_NAME" == "Darwin" ]]; then
    IS_MACOS=1
    OS_LABEL="macOS"
    DATA_DIR="$HOME/Library/Application Support/RenamePaper"
    SHARED_MODELS_DIR="$HOME/Library/Application Support/models"
    MACOS_APP_DIR="$HOME/Applications/ReNamePaper.app"
else
    OS_LABEL="Linux"
    DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/renamepaper"
    SHARED_MODELS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/models"
    MACOS_APP_DIR=""
fi

CLI_MODE="${1:-}"
VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
# While .venv is being recreated, the working one is kept in .venv.old until the new one passed its self-test
VENV_OLD="$SCRIPT_DIR/.venv.old"
VENV_READY_FILE="$VENV_DIR/.renamepaper-ready"
HELPER="$SCRIPT_DIR/scripts/installer_helper.py"
DESKTOP_APP_FILE="${XDG_DATA_HOME:-$HOME/.local/share}/applications/renamepaper.desktop"

# The desktop folder name is localized (e.g. ~/Schreibtisch on German systems)
find_desktop_dir() {
    local dir=""
    local cfg="${XDG_CONFIG_HOME:-$HOME/.config}/user-dirs.dirs"
    if command -v xdg-user-dir >/dev/null 2>&1; then
        dir="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    elif [[ -r "$cfg" ]]; then
        dir="$(sed -n 's/^XDG_DESKTOP_DIR="\(.*\)"$/\1/p' "$cfg" | tail -n 1)"
        dir="${dir/#\$HOME/$HOME}"
    fi
    # "$HOME" itself means that the desktop folder is disabled or not set up
    if [[ -z "$dir" || "${dir%/}" == "${HOME%/}" || ! -d "$dir" ]]; then
        dir="$HOME/Desktop"
    fi
    printf '%s' "${dir%/}"
}

DESKTOP_DIR="$(find_desktop_dir)"
DESKTOP_SHORTCUT_FILE="$DESKTOP_DIR/renamepaper.desktop"

BEST_PY_VER=""
BEST_PY_EXE=""
BEST_PY_SCORE=0

echo "===================================================================="
echo "  ReNamePaper - Local Installer / Updater / Uninstaller ($OS_LABEL)"
echo "===================================================================="
echo ""

# Portable lowercase helper (compatible with macOS's default Bash 3.2)
to_lower() {
    printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

resolve_real_path() {
    local target="$1"
    if command -v realpath >/dev/null 2>&1; then
        realpath "$target" 2>/dev/null || printf '%s' "$target"
    elif readlink -f "$target" >/dev/null 2>&1; then
        readlink -f "$target"
    else
        printf '%s' "$target"
    fi
}

ask_yes_no() {
    local prompt="$1"
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 0
    fi
    local resp=""
    while true; do
        read -r -p "$prompt [Y/n] (Enter = Yes): " resp || resp="n"
        resp="$(to_lower "$resp")"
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
    resp="$(to_lower "$resp")"
    [[ "$resp" == "y" || "$resp" == "yes" ]]
}

choose_and_download_ai_model() {
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 0
    fi
    echo ""
    echo "For high-quality semantic summaries of long titles (including abstract)"
    echo "and metadata fallback, ReNamePaper can download a local AI model (no Ollama):"
    echo "  [1] Gemma 4 E2B (Default)  - ~3.1 GB download, needs ~3 GB free RAM, fast (Recommended)"
    echo "  [2] Qwen3.5-4B  (Optional) - ~2.7 GB download, needs ~4 GB free RAM, slower, more accurate titles"
    echo "  [3] Both                   - ~5.8 GB download, Gemma 4 E2B active, switch anytime in Settings"
    echo "                               (only the active model is loaded into RAM)"
    echo "  [N] Skip                   - Use fast 0 MB offline rule-based shortener instead"
    echo ""
    echo "  Engine source: https://github.com/ggml-org/llama.cpp/releases (MIT, ~25 MB)"
    echo "  Model sources: https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF (Apache-2.0)"
    echo "                 https://huggingface.co/unsloth/Qwen3.5-4B-GGUF (Apache-2.0)"
    echo "  (You can download, switch, or delete models anytime later in Settings.)"
    echo ""
    local mresp=""
    while true; do
        read -r -p "Choose AI model [1 = Gemma 4 E2B / 2 = Qwen3.5-4B / 3 = both / n = skip] (Enter = 1): " mresp || mresp="n"
        mresp="$(to_lower "$mresp")"
        case "$mresp" in
            ""|1|gemma|y|yes)
                "$VENV_PYTHON" "$HELPER" download-model gemma-4-e2b || true
                return 0
                ;;
            2|4b)
                echo "[NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis and unloads automatically after 60 s idle."
                "$VENV_PYTHON" "$HELPER" download-model qwen3.5-4b || true
                return 0
                ;;
            3|b|both)
                echo "[NOTE] Qwen3.5-4B needs ~4 GB of free RAM during analysis when selected in Settings."
                "$VENV_PYTHON" "$HELPER" download-model both || true
                return 0
                ;;
            n|no|skip)
                echo "[INFO] Skipped AI model download (offline rule-based shortener active)."
                return 0
                ;;
            *)
                echo "Please enter 1 (or Enter) for Gemma 4 E2B, 2 for Qwen3.5-4B, 3 for both, or n to skip."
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
        /opt/homebrew/bin/python3.14 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3 \
        /usr/local/bin/python3.14 /usr/local/bin/python3.13 /usr/local/bin/python3.12 /usr/local/bin/python3.11 /usr/local/bin/python3 \
        /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
        /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
        /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
        /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
        /usr/bin/python3.14 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11 \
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
        real="$(resolve_real_path "$c")"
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
        if (( IS_MACOS )); then
            echo "        On macOS, install Python via Homebrew or python.org:"
            echo "          brew install python@3.13"
            echo "          https://www.python.org/downloads/macos/"
        else
            echo "        On Debian/Ubuntu, install it with:"
            echo "          sudo apt update && sudo apt install python${minor}-venv"
            echo "        On Fedora: sudo dnf install python3"
            echo "        On Arch:   sudo pacman -S python"
        fi
        return 1
    fi
    return 0
}

check_qt_linux_hint() {
    if (( IS_MACOS )); then
        return 0
    fi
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

create_macos_app() {
    local app_contents="$MACOS_APP_DIR/Contents"
    local app_macos="$app_contents/MacOS"
    local app_res="$app_contents/Resources"
    local app_ver="0.11.0"
    app_ver="$("$VENV_PYTHON" -c "import renamepaper; print(renamepaper.__version__)" 2>/dev/null || echo "0.11.0")"

    mkdir -p "$app_macos" "$app_res"
    chmod +x "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true

    cat > "$app_macos/ReNamePaper" <<EOF
#!/usr/bin/env bash
exec "$SCRIPT_DIR/start.sh" "\$@"
EOF
    chmod +x "$app_macos/ReNamePaper"

    local icon_key=""
    if command -v iconutil >/dev/null 2>&1; then
        local tmp_iconset=""
        tmp_iconset="$(mktemp -d)/ReNamePaper.iconset"
        if "$VENV_PYTHON" "$HELPER" render-macos-icon "$tmp_iconset" >/dev/null 2>&1; then
            if iconutil -c icns "$tmp_iconset" -o "$app_res/ReNamePaper.icns" >/dev/null 2>&1; then
                icon_key="    <key>CFBundleIconFile</key>
    <string>ReNamePaper</string>"
            fi
        fi
        rm -rf "$(dirname "$tmp_iconset")" 2>/dev/null || true
    fi

    cat > "$app_contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>ReNamePaper</string>
    <key>CFBundleDisplayName</key>
    <string>ReNamePaper</string>
    <key>CFBundleIdentifier</key>
    <string>io.github.yahyashubbak.renamepaper</string>
    <key>CFBundleVersion</key>
    <string>$app_ver</string>
    <key>CFBundleShortVersionString</key>
    <string>$app_ver</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>ReNamePaper</string>
$icon_key
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
    <key>CFBundleDocumentTypes</key>
    <array>
        <dict>
            <key>CFBundleTypeName</key>
            <string>PDF Document</string>
            <key>CFBundleTypeRole</key>
            <string>Editor</string>
            <key>LSHandlerRank</key>
            <string>Alternate</string>
            <key>LSItemContentTypes</key>
            <array>
                <string>com.adobe.pdf</string>
            </array>
        </dict>
    </array>
</dict>
</plist>
EOF

    echo "[OK] macOS app launcher created: $MACOS_APP_DIR"
    echo "     (Launch via Spotlight/Applications, drag PDFs onto it, or use Finder 'Open With'.)"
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

    offer_desktop_shortcut
}

offer_desktop_shortcut() {
    if [[ "$CLI_MODE" == "--no-prompt" ]]; then
        return 0
    fi
    if [[ ! -d "$DESKTOP_DIR" ]]; then
        echo "[INFO] No desktop folder found ($DESKTOP_DIR), skipping the Desktop shortcut."
        return 0
    fi
    if ask_yes_no "Also create a shortcut on your Desktop ($DESKTOP_DIR)?"; then
        cp "$DESKTOP_APP_FILE" "$DESKTOP_SHORTCUT_FILE"
        chmod +x "$DESKTOP_SHORTCUT_FILE"
        echo "[OK] Desktop shortcut created: $DESKTOP_SHORTCUT_FILE"
    fi
}

launch_app() {
    if (( IS_MACOS )) && [[ -d "$MACOS_APP_DIR" ]]; then
        open "$MACOS_APP_DIR"
    else
        nohup "$SCRIPT_DIR/start.sh" >/dev/null 2>&1 &
    fi
}

do_fresh_install() {
    if [[ -z "$BEST_PY_EXE" ]]; then
        echo "[ERROR] No compatible Python version found on this system."
        echo "        Required: Python 3.11 to 3.14 (for PyMuPDF / PySide6)."
        echo ""
        if (( IS_MACOS )); then
            echo "Please install e.g. Python 3.13 via Homebrew or python.org:"
            echo "  Homebrew:   brew install python@3.13"
            echo "  python.org: https://www.python.org/downloads/macos/"
        else
            echo "Please install e.g. Python 3.13 or 3.12 via your package manager:"
            echo "  Ubuntu/Debian: sudo apt install python3 python3-venv"
            echo "  Fedora:        sudo dnf install python3"
            echo "  Arch:          sudo pacman -S python"
        fi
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
    echo "     - Gemma 4 E2B (~3.1 GB, needs ~3 GB free RAM, fast - Default)"
    echo "     - Qwen3.5-4B  (~2.7 GB, needs ~4 GB free RAM, slower, more accurate titles - Optional)"
    echo "     for semantic title/abstract summarization and metadata fallback (no Ollama)."
    if (( IS_MACOS )); then
        echo "  5. Optional: Create a native macOS app launcher (~/Applications/ReNamePaper.app)."
    else
        echo "  5. Optional: Create an application menu / Desktop launcher (.desktop)."
    fi
    echo ""
    echo "Note: Your system-wide Python packages will NOT be modified."
    echo ""

    if ! ask_yes_no "Start installation now?"; then
        echo ""
        echo "Installation cancelled."
        exit 0
    fi

    check_venv_support "$BEST_PY_EXE" "$BEST_PY_VER"
    build_venv
    finish_fresh_install
}

build_venv() {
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
    touch "$VENV_READY_FILE"
    echo "[OK] All modules loaded and ready."
}

restore_old_venv() {
    local code=$?
    trap - EXIT INT TERM
    if [[ -d "$VENV_OLD" ]]; then
        rm -rf "$VENV_DIR"
        mv "$VENV_OLD" "$VENV_DIR"
        echo ""
        echo "[ERROR] The new environment could not be set up."
        echo "        The previous installation was restored and works as before."
    fi
    exit "$code"
}

# Recreate .venv with $BEST_PY_EXE; on any failure or Ctrl+C the previous environment is restored
recreate_venv() {
    rm -rf "$VENV_OLD"
    trap restore_old_venv EXIT
    trap 'exit 130' INT TERM
    mv "$VENV_DIR" "$VENV_OLD"
    build_venv
    trap - EXIT INT TERM
    rm -rf "$VENV_OLD"
}

# A recreation that was killed halfway leaves .venv.old behind
recover_interrupted_recreation() {
    [[ -d "$VENV_OLD" ]] || return 0
    if [[ -f "$VENV_READY_FILE" && -x "$VENV_PYTHON" ]]; then
        rm -rf "$VENV_OLD"
    else
        rm -rf "$VENV_DIR"
        mv "$VENV_OLD" "$VENV_DIR"
        echo "[INFO] Restored the previous installation after an interrupted update."
        echo ""
    fi
}

finish_fresh_install() {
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

    if (( IS_MACOS )); then
        if ask_yes_no "Create a macOS app launcher in ~/Applications (ReNamePaper.app)?"; then
            create_macos_app
        fi
    else
        if ask_yes_no "Create an application menu entry (.desktop) for ReNamePaper?"; then
            create_desktop_entry
        fi
    fi

    echo ""
    if ask_yes_no "Launch ReNamePaper now?"; then
        launch_app
    fi
}

check_app_version() {
    "$VENV_PYTHON" "$HELPER" check-app-version || true
    echo ""
}

do_update() {
    local cur_venv_py="$1"
    echo ""
    echo "--- Update Mode ---"
    echo "What this update will do:"
    echo "  1. Uses pip's dependency resolver (dry-run) to check which packages can be"
    echo "     upgraded safely without violating dependency constraints."
    echo "  2. After your confirmation, upgrades only those conflict-free packages,"
    echo "     and verifies consistency (pip check)."
    echo "     It does not download a new ReNamePaper version, but tells you if there is one."
    echo "  3. Checks whether a local AI model (Gemma 4 E2B or Qwen3.5-4B) is installed."
    echo ""

    check_app_version

    local recreated=0
    if [[ -n "$BEST_PY_VER" ]]; then
        if "$VENV_PYTHON" "$HELPER" is-newer "$BEST_PY_VER" >/dev/null 2>&1; then
            echo "[INFO] A newer compatible Python version is available on your system:"
            echo "       Current in .venv: $cur_venv_py   |   Available: Python $BEST_PY_VER"
            if [[ "$CLI_MODE" != "--no-prompt" ]] && ask_yes_no "Recreate .venv cleanly using Python $BEST_PY_VER?"; then
                if check_venv_support "$BEST_PY_EXE" "$BEST_PY_VER"; then
                    recreate_venv
                    recreated=1
                else
                    echo "[INFO] Keeping the current .venv ($cur_venv_py)."
                fi
            fi
            echo ""
        fi
    fi

    local upd_code=0
    if (( ! recreated )); then
        "$VENV_PYTHON" "$HELPER" check-updates || upd_code=$?
    fi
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
    if (( IS_MACOS )) && [[ -d "$MACOS_APP_DIR" ]]; then
        create_macos_app
    fi
    "$VENV_PYTHON" "$HELPER" update-engine || true
    echo "[OK] Update finished. ReNamePaper $("$VENV_PYTHON" -c 'import renamepaper; print(renamepaper.__version__)') is ready."

    if [[ "$CLI_MODE" != "--no-prompt" ]]; then
        echo ""
        if ! "$VENV_PYTHON" "$HELPER" model-status >/dev/null 2>&1; then
            choose_and_download_ai_model
        fi
        if (( ! IS_MACOS )) && [[ -f "$DESKTOP_APP_FILE" && -d "$DESKTOP_DIR" && ! -e "$DESKTOP_SHORTCUT_FILE" ]]; then
            echo ""
            offer_desktop_shortcut
        fi
        echo ""
        if ask_yes_no "Launch ReNamePaper now?"; then
            launch_app
        fi
    fi
}

do_remove() {
    echo ""
    echo "--- Uninstall (Remove) ---"
    echo "What this will do:"
    echo "  1. Completely remove the virtual environment \".venv\" from this folder."
    if (( IS_MACOS )); then
        echo "  2. Remove the macOS app launcher (~/Applications/ReNamePaper.app), if present."
    else
        echo "  2. Remove the menu/Desktop launcher (.desktop), if present."
    fi
    echo "  3. Ask separately whether to delete saved settings & local AI model in:"
    echo "     \"$DATA_DIR\""
    echo "     \"$SHARED_MODELS_DIR\""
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

    if (( IS_MACOS )); then
        if [[ -d "$MACOS_APP_DIR" ]]; then
            rm -rf "$MACOS_APP_DIR"
            echo "[OK] macOS app launcher removed ($MACOS_APP_DIR)."
        fi
    else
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
    fi

    # Healthpy uses the Qwen model as well if it has put its own part of it into the shared folder
    local qwen_name="Qwen3.5-4B-Q4_K_M.gguf" healthpy_file="$SHARED_MODELS_DIR/Qwen3.5-4B-mmproj-F16.gguf"
    if [[ -d "$DATA_DIR" ]]; then
        echo ""
        echo "The folder \"$DATA_DIR\" contains saved settings,"
        echo "custom journal abbreviations, the AI engine, and AI models of earlier versions."
        if ask_no_default "Delete this folder as well?"; then
            if [[ -f "$DATA_DIR/models/$qwen_name" && -f "$healthpy_file" && ! -e "$SHARED_MODELS_DIR/$qwen_name" ]]; then
                mv "$DATA_DIR/models/$qwen_name" "$SHARED_MODELS_DIR/"
            fi
            rm -rf "$DATA_DIR"
            echo "[OK] \"$DATA_DIR\" deleted."
        else
            echo "[INFO] Settings were kept."
        fi
    fi

    # Other programs may keep their models in this folder too: exact names only
    local gemma="$SHARED_MODELS_DIR/gemma-4-E2B-it-Q4_K_M.gguf" qwen="$SHARED_MODELS_DIR/$qwen_name"
    local model_files=("$gemma" "$gemma.part" "$qwen.part") file found=0
    if [[ -f "$qwen" && -f "$healthpy_file" ]]; then
        echo ""
        echo "[INFO] \"$qwen\" stays, because Healthpy uses it too."
    else
        model_files+=("$qwen")
    fi
    for file in "${model_files[@]}"; do
        if [[ -f "$file" ]]; then found=1; fi
    done
    if (( found )); then
        echo ""
        echo "The folder \"$SHARED_MODELS_DIR\" contains"
        echo "downloaded AI models (~2.7 - 5.8 GB) of ReNamePaper."
        if ask_no_default "Delete these models as well?"; then
            rm -f "${model_files[@]}"
            rmdir "$SHARED_MODELS_DIR" 2>/dev/null || true
            echo "[OK] AI models deleted."
        else
            echo "[INFO] AI models were kept."
        fi
    fi

    echo ""
    echo "===================================================================="
    echo "  Uninstallation complete"
    echo "===================================================================="
}

# --- Main flow ---
recover_interrupted_recreation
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
    echo "                dependencies, and looks for a new ReNamePaper version."
    echo "  [R] Remove  - Cleanly removes \".venv\" (and optionally launcher, AI model,"
    echo "                and settings) from your system."
    echo "  [N] Cancel"
    echo ""
    ACTION=""
    read -r -p "Choose an option (update / remove / n) [Enter = update]: " ACTION || ACTION="n"
    ACTION="$(to_lower "$ACTION")"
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
