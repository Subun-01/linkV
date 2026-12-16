#!/usr/bin/env bash
# linkV installer. User space only: it never runs sudo. Safe to run again: every step checks first.
#   1 programs   2 linkV (.venv)   3 downloads (sha256-checked)   4 whisper.cpp build
#   5 Piper      6 systemd user service   7 hotkey Ctrl+Alt+Space   then: linkv doctor
# Undo: ./uninstall.sh  (add --purge to also delete the ~2.5 GB of models and tools)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
REPO=$PWD
DATA="$HOME/.local/share/linkv"
LINKV="$REPO/.venv/bin/linkv"
step() { printf '\n== %s\n' "$*"; }

step "1/7 programs"
# The ONE optional root step is printed here, never run: you decide whether to run it.
missing=()
for p in python3 pw-record pw-play wpctl notify-send gsettings systemctl systemd-run busctl loginctl pkill; do
    command -v "$p" >/dev/null || missing+=("$p")
done
python3 -c "import ensurepip" 2>/dev/null || missing+=("python3-venv")
if ((${#missing[@]})); then
    echo "missing: ${missing[*]}"
    echo "on Ubuntu: sudo apt install python3-venv pipewire-bin wireplumber libnotify-bin"
    exit 1
fi
# The path goes into a systemd unit and a GNOME shortcut: keep it to plain characters.
if [[ ! "$REPO" =~ ^[A-Za-z0-9/._-]+$ ]]; then
    echo "please put linkV in a folder whose path has no spaces or special characters: $REPO"
    exit 1
fi
echo "ok"

step "2/7 linkV itself, in $REPO/.venv"
if [ -x "$LINKV" ]; then
    echo "already installed"
else
    python3 -m venv .venv
    .venv/bin/pip install --quiet -e .
fi

step "3/7 downloads, each checked against models/MANIFEST.toml (sha256)"
# Stop the daemon first: unpacking must not overwrite programs that are running.
systemctl --user stop linkv.service 2>/dev/null || true
"$LINKV" fetch

step "4/7 whisper.cpp (speech recognition), built for Vulkan"
W="$DATA/src/whisper/tree"
if [ -x "$W/build-vulkan/bin/whisper-cli" ]; then
    echo "already built"
else
    for p in cmake ninja g++ glslc; do
        command -v "$p" >/dev/null || { echo "missing $p; on Ubuntu: sudo apt install cmake ninja-build g++ glslc libvulkan-dev spirv-headers"; exit 1; }
    done
    echo "building (a few minutes; log: $DATA/src/whisper/build-vulkan.log)"
    cmake -S "$W" -B "$W/build-vulkan" -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON \
        -DWHISPER_BUILD_TESTS=OFF > "$DATA/src/whisper/build-vulkan.log" 2>&1
    cmake --build "$W/build-vulkan" -j4 --target whisper-cli >> "$DATA/src/whisper/build-vulkan.log" 2>&1
fi

step "5/7 Piper (speech output), in its own venv"
if "$DATA/piper-venv/bin/python" -c "import piper" 2>/dev/null; then
    echo "already installed"
elif ! python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 14))'; then
    echo "SKIPPED: the pinned Piper wheels are for Python 3.14. linkV works, but replies are not spoken."
else
    python3 -m venv "$DATA/piper-venv"
    local_wheels=()
    [ -d "$DATA/dl/piper" ] && local_wheels=(--no-index --find-links "$DATA/dl/piper")
    "$DATA/piper-venv/bin/pip" install --quiet --require-hashes --only-binary=:all: "${local_wheels[@]}" \
        -r models/piper-requirements.txt
fi

step "6/7 systemd user service (starts with your desktop session)"
mkdir -p "$HOME/.config/systemd/user"
sed "s|@LINKV@|$LINKV|" systemd/linkv.service > "$HOME/.config/systemd/user/linkv.service"
systemctl --user daemon-reload
systemctl --user enable linkv.service
systemctl --user restart linkv.service
echo "ok (logs: journalctl --user -u linkv)"

step "7/7 hotkey"
"$LINKV" hotkey install

step "check"
"$LINKV" doctor
