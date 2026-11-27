#!/usr/bin/env bash

set -Eeuo pipefail

APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

PYTHON_VERSION="3.14"

echo "========================================"
echo " AivisVoiceBridge Installer"
echo "========================================"
echo ""

# Check platform

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "Error: This installer supports Linux only."
    exit 1
fi

if [[ "$EUID" -eq 0 ]]; then
    echo "Error: Do not run this installer as root."
    exit 1
fi

# Check project files

for file in \
    main.py \
    pyproject.toml \
    uv.lock \
    settings/config.json.example
do
    if [[ ! -f "$file" ]]; then
        echo "Error: Required file not found: $file"
        exit 1
    fi
done

# Check uv

echo "[1/6] Checking uv..."

export PATH="$HOME/.local/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    echo "uv is not installed."
    echo ""
    echo "Official installer:"
    echo "https://astral.sh/uv/install.sh"
    echo ""

    read -r -p "Install uv? [y/N]: " answer

    case "$answer" in
        y|Y|yes|YES)
            if ! command -v curl >/dev/null 2>&1; then
                echo "Error: curl is required."
                echo "On Ubuntu/Debian:"
                echo "  sudo apt install curl"
                exit 1
            fi

            UV_INSTALLER="$(mktemp)"
            trap 'rm -f -- "$UV_INSTALLER"' EXIT

            curl \
                --proto '=https' \
                --tlsv1.2 \
                -fsSL \
                https://astral.sh/uv/install.sh \
                -o "$UV_INSTALLER"

            UV_NO_MODIFY_PATH=1 sh "$UV_INSTALLER"

            rm -f -- "$UV_INSTALLER"
            trap - EXIT

            export PATH="$HOME/.local/bin:$PATH"
            ;;
        *)
            echo "Installation cancelled."
            exit 1
            ;;
    esac
fi

if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv could not be found."
    exit 1
fi

uv --version

# Install Python

echo ""
echo "[2/6] Preparing Python $PYTHON_VERSION..."

uv python install "$PYTHON_VERSION"

# Install Python dependencies

echo ""
echo "[3/6] Installing Python dependencies..."

uv sync \
    --locked \
    --python "$PYTHON_VERSION" \
    --managed-python

# Check runtime dependencies

echo ""
echo "[4/6] Checking runtime dependencies..."

uv run --locked --managed-python python -c \
    'import aiohttp, twitchAPI, flask, numpy; print("Python dependencies: OK")'

if ! uv run --locked --managed-python python -c \
    'import sounddevice; print(sounddevice.get_portaudio_version())'
then
    echo ""
    echo "Error: PortAudio initialization failed."
    echo "On Ubuntu/Debian, try:"
    echo "  sudo apt install libportaudio2"
    echo ""
    echo "Then run ./install.sh again."
    exit 1
fi

if ! uv run --locked --managed-python python -c \
    'import tkinter; print("Tkinter:", tkinter.TkVersion)'
then
    echo ""
    echo "Error: Tkinter is not available."
    echo "Check the Python installation and system libraries."
    exit 1
fi

# Check optional dependencies

echo ""
echo "[5/6] Checking optional dependencies..."

if command -v playerctl >/dev/null 2>&1; then
    echo "playerctl: OK"
else
    echo "Warning: playerctl is not installed."
    echo "Automatic music information posting"
    echo "requires playerctl."
    echo ""
    echo "On Ubuntu/Debian:"
    echo "  sudo apt install playerctl"
    echo ""
    echo "This dependency is optional."
fi

# Prepare configuration

echo ""
echo "[6/6] Preparing configuration..."

CONFIG="settings/config.json"
EXAMPLE="settings/config.json.example"

if [[ ! -e "$CONFIG" && ! -L "$CONFIG" ]]; then
    (
        umask 077
        cp -- "$EXAMPLE" "$CONFIG"
    )

    echo "Configuration file created."
else
    echo "Existing configuration preserved."
fi

# Installation completed

echo ""
echo "========================================"
echo " Installation completed successfully!"
echo "========================================"
echo ""

uv run --locked --managed-python python --version

echo ""
echo "Start AivisVoiceBridge:"
echo "  uv run --locked main.py"
echo ""
echo "Start Web UI:"
echo "  uv run --locked -m webui.app"
echo ""
echo "Audio test:"
echo "  uv run --locked main.py --audio-test"
echo ""
echo "Web UI URL:"
echo "  http://127.0.0.1:17564"
echo ""
echo "Configure Twitch and start your TTS engine"
echo "before using AivisVoiceBridge."