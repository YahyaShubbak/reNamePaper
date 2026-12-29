#!/usr/bin/env bash
# Installs and starts the program in this folder (Linux, macOS). See --help.
#
# This file only makes sure that uv and a Python are there; everything else is
# in scripts/launcher.py. Both are the same in every project and maintained in
# the "launcher" folder, so change them there. Works with bash 3.2 (macOS).
set -u

UV_VERSION=0.14.0
PYTHON_VERSION=3.14  # the newest one that the projects allow, otherwise uv downloads a second one for them
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1
export LAUNCHER_STARTER="$here/$(basename "${BASH_SOURCE[0]}")"

# A double click in a file manager gives no terminal. Then nobody sees the questions, and nothing on the screen shows
# that the program is running, or ends it. Menu entries and scripts pass arguments, so they are left alone.
open_terminal() {
    local terminal
    for terminal in xdg-terminal-exec x-terminal-emulator konsole gnome-terminal ptyxis kgx xfce4-terminal kitty alacritty foot xterm; do
        command -v "$terminal" >/dev/null || continue
        case "$terminal" in
            xdg-terminal-exec | kitty | foot) set -- ;;
            gnome-terminal | ptyxis | kgx) set -- -- ;;
            xfce4-terminal) set -- -x ;;
            *) set -- -e ;;
        esac
        exec "$terminal" "$@" env LAUNCHER_WINDOW=1 bash "$LAUNCHER_STARTER"
    done
}
if [ $# -eq 0 ] && [ ! -t 0 ] && [ ! -t 1 ] && [ ! -t 2 ] &&
    [ -z "${LAUNCHER_WINDOW:-}" ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    open_terminal
fi

assume_yes=
for arg in "$@"; do
    case "$arg" in
        --yes) assume_yes=1 ;;
        --install | --update | --uninstall) ;;
        *) break ;;  # from here on, the arguments are for the program
    esac
done

stop() {
    echo "$1" >&2
    if [ ! -t 2 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v notify-send >/dev/null; then
        notify-send "$(basename "$here")" "$1"  # started from a menu entry
    fi
    if [ -n "${LAUNCHER_WINDOW:-}" ] && [ -t 0 ]; then
        read -r -p "Press Enter to close this window. " _
    fi
    exit 1
}

# Enter means yes, the end of input means no.
confirm() {
    [ -z "$assume_yes" ] || return 0
    [ -t 0 ] || return 1
    local answer
    while true; do
        read -r -p "$1 [Y/n] " answer || { echo; return 1; }
        case "$answer" in
            "" | [Yy] | [Yy]es | [Jj] | [Jj]a) return 0 ;;
            [Nn] | [Nn]o | [Nn]ein) return 1 ;;
        esac
        echo "Please answer y or n."
    done
}

find_uv() {
    local candidate
    for candidate in "$(command -v uv)" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
        if [ -x "$candidate" ]; then uv="$candidate"; return 0; fi
    done
    return 1
}

install_uv() {
    if command -v pacman >/dev/null; then
        sudo pacman -S --needed ${assume_yes:+--noconfirm} uv
    elif command -v brew >/dev/null; then
        brew install uv
    else
        command -v curl >/dev/null || stop "curl is missing. Please install it and try again."
        # First the whole file, then run it: half a download must not be run.
        local script
        script="$(mktemp)" &&
            curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" -o "$script" &&
            UV_NO_MODIFY_PATH=1 sh "$script"
        local result=$?
        rm -f "$script"
        return $result
    fi
}

uv=
if ! find_uv; then
    echo "This program needs uv, which installs Python and the packages into this folder."
    echo "More about uv: https://docs.astral.sh/uv/"
    confirm "Install uv now?" || stop "uv is missing. Run $LAUNCHER_STARTER in a terminal to install it."
    install_uv || stop "uv could not be installed."
    find_uv || stop "uv was installed, but not found. Open a new terminal and try again."
fi

if ! "$uv" --no-config python find --system ">=3.11" >/dev/null 2>&1; then
    confirm "Python 3.11 or newer is missing. Download it with uv (only for your user)?" ||
        stop "Python is missing. Run $LAUNCHER_STARTER in a terminal to install it."
    "$uv" --no-config python install "$PYTHON_VERSION" || stop "Python could not be downloaded."
fi

exec "$uv" --no-config run --quiet --script "$here/scripts/launcher.py" "$@"
