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
    commands/desktop.py \
    webui/avb-app-icon.png \
    pyproject.toml \
    uv.lock \
    settings/config.json.example
do
    if [[ ! -f "$file" ]]; then
        echo "Error: Required file not found: $file"
        exit 1
    fi
done

# The Public OAuth and configuration readers require user-owned directories
# without group/other write access. Fresh clones should use umask 022.
for directory in "$APP_DIR" "$APP_DIR/settings"; do
    if [[ ! -d "$directory" || -L "$directory" || ! -O "$directory" ]]; then
        echo "Error: Check the owner and directory type: $directory"
        exit 1
    fi
    mode="$(stat -c '%a' -- "$directory")"
    if (( (8#$mode & 8#022) != 0 )); then
        echo "Error: Group or other users can write to: $directory (mode $mode)"
        if [[ "$mode" == "775" || "$mode" == "770" ]]; then
            echo "For a trusted local installation, remove only group write permission:"
            printf '  chmod g-w -- %q\n' "$directory"
            echo "Then run ./install.sh again."
        else
            echo "Review the permissions before continuing. No permissions have been changed."
        fi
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
                echo "On Fedora:"
                echo "  sudo dnf install curl"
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
    echo "On Fedora, try:"
    echo "  sudo dnf install portaudio"
    echo ""
    echo "Then run ./install.sh again."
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
    echo "On Fedora:"
    echo "  sudo dnf install playerctl"
    echo ""
    echo "This dependency is optional."
fi

# Check optional Docker support.
DOCKER_AVAILABLE=false
COMPOSE_AVAILABLE=false
DOCKER_ACCESSIBLE=false
NVIDIA_AVAILABLE=false

echo ""
echo "Checking optional Docker support..."

if command -v docker >/dev/null 2>&1; then
    DOCKER_AVAILABLE=true
    echo "Docker: installed"

    if docker compose version >/dev/null 2>&1; then
        COMPOSE_AVAILABLE=true
        docker compose version
    else
        echo "Docker Compose: not available"
    fi

    if docker info >/dev/null 2>&1; then
        DOCKER_ACCESSIBLE=true
        echo "Docker daemon: accessible"
    else
        echo "Docker daemon: not accessible"
        echo "Check Docker service and permissions."
    fi
else
    echo "Docker: not installed (optional)"
fi

echo ""
echo "Checking optional NVIDIA GPU support..."

if command -v nvidia-smi >/dev/null 2>&1 &&
    nvidia-smi -L >/dev/null 2>&1
then
    NVIDIA_AVAILABLE=true
    echo "NVIDIA GPU and driver: detected"
    nvidia-smi -L
else
    echo "NVIDIA GPU support: not detected"
    echo "CPU-based TTS engines can still be used."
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

# Register the desktop launcher for this user only.
echo ""
echo "Registering the AivisVoiceBridge desktop launcher..."
if ! "$APP_DIR/.venv/bin/python" -B -m commands.desktop --register; then
    echo "Warning: Desktop registration needs review. The command-line Web UI is still available."
fi

# Installation completed

echo ""
echo "========================================"
echo " Installation completed successfully!"
echo "========================================"
echo ""
echo "If uv is not found in a new terminal, run:"
echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
echo ""

uv run --locked --managed-python python --version

echo ""
echo "Launch AivisVoiceBridge from the application menu, or use:"
echo "  uv run --locked -m webui.app"
echo ""
echo "Command-line reading (after authorization):"
echo "  uv run --locked main.py"
echo ""
echo "Audio test:"
echo "  uv run --locked main.py --audio-test"
echo ""
echo "Web UI URL:"
echo "  http://127.0.0.1:17564"
echo ""
echo "Open the Web UI to authorize Twitch and start reading comments."
echo "A running AivisSpeech or VOICEVOX engine is required."
echo "If an existing tokens/ directory has group-write permission,"
echo "the Web UI can offer a permission repair. No legacy tokens are removed."

echo ""
echo "========================================"
echo " Optional TTS Engine Setup"
echo "========================================"
echo ""
echo "AivisVoiceBridge requires a running TTS engine."
echo "Existing AivisSpeech or VOICEVOX engines"
echo "can be used without Docker."
echo ""

if [[ "$DOCKER_AVAILABLE" == true &&
      "$COMPOSE_AVAILABLE" == true &&
      "$DOCKER_ACCESSIBLE" == true ]]
then
    echo "Start CPU-based TTS engines:"
    echo "  docker compose up -d"
    echo ""

    if [[ "$NVIDIA_AVAILABLE" == true ]]; then
        echo "Start NVIDIA GPU-based TTS engines:"
        echo "  docker compose -f compose.yaml -f compose.gpu.yaml up -d"
        echo ""
        echo "GPU mode requires:"
        echo "  - Compatible NVIDIA GPU and driver"
        echo "  - NVIDIA Container Toolkit"
        echo "  - Docker Compose 2.30.0 or later"
        echo ""
    else
        echo "NVIDIA GPU support was not detected."
        echo "Use the CPU-based TTS engines."
        echo ""
    fi

    echo "Stop TTS engines:"
    echo "  docker compose stop"
    echo ""
    echo "Engine data is stored in Docker named volumes."
    echo "Do not use 'docker compose down -v'"
    echo "unless you intend to delete engine data."
else
    echo "Docker Compose is not currently available for use."
    echo "You can install or configure Docker separately,"
    echo "or use an existing TTS engine."
fi

echo ""
echo "Default TTS engine URLs:"
echo "  AivisSpeech: http://127.0.0.1:10101"
echo "  VOICEVOX:    http://127.0.0.1:50021"
echo ""
echo "Docker containers have not been started automatically."
echo "See README.md for setup instructions."
echo ""
