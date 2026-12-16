#!/usr/bin/env bash

set -Eeuo pipefail

APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

VENV_DIR="$APP_DIR/.venv"

echo "========================================"
echo " AivisVoiceBridge Uninstaller"
echo "========================================"
echo ""

# Check platform

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "Error: This uninstaller supports Linux only."
    exit 1
fi

if [[ "$EUID" -eq 0 ]]; then
    echo "Error: Do not run this uninstaller as root."
    exit 1
fi

# Check project directory

if [[ ! -f main.py || ! -f pyproject.toml ]]; then
    echo "Error: Invalid application directory."
    exit 1
fi

# Check virtual environment

if [[ -L "$VENV_DIR" ]]; then
    echo "Error: .venv is a symbolic link."
    echo "Check its destination and remove it manually."
    exit 1
fi

if [[ ! -e "$VENV_DIR" ]]; then
    echo "Virtual environment is already absent."
    echo "Nothing to uninstall."
    exit 0
fi

if [[ ! -d "$VENV_DIR" || ! -f "$VENV_DIR/pyvenv.cfg" ]]; then
    echo "Error: .venv is not a recognized virtual environment."
    exit 1
fi

# Explain what will be removed

echo "Stop AivisVoiceBridge and its Web UI"
echo "before continuing."
echo ""
echo "The following directory will be removed:"
echo "  $VENV_DIR"
echo "This installation's desktop launcher will also be removed."
echo ""
echo "The following items will be preserved:"
echo "  - Configuration files"
echo "  - Authentication tokens"
echo "  - Dictionaries"
echo "  - Source code"
echo "  - Virtual environment backups"
echo "  - uv and managed Python installations"
echo "  - System packages"
echo "  - TTS engines"
echo "  - Desktop launch logs and other user data"
echo ""

# Confirm uninstallation

read -r -p "Remove the virtual environment? [y/N]: " answer

case "$answer" in
    y|Y|yes|YES)
        if ! /usr/bin/python3 -B -m commands.desktop --unregister; then
            echo "Desktop registration needs review. No virtual environment was removed."
            exit 1
        fi
        rm -rf -- "$VENV_DIR"
        ;;
    *)
        echo ""
        echo "Uninstallation cancelled."
        exit 0
        ;;
esac

# Uninstallation completed

echo ""
echo "========================================"
echo " Uninstallation completed successfully!"
echo "========================================"
echo ""
echo "Your configuration and user data have been preserved."
echo ""
echo "To reinstall AivisVoiceBridge:"
echo "  ./install.sh"