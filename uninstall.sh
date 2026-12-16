#!/usr/bin/env bash
# Undo install.sh. User space only. Keeps the models and tools in ~/.local/share/linkv
# (about 2.5 GB) unless you add --purge. Keeps your macros in ~/.config/linkv. Keeps this folder.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
UNIT="$HOME/.config/systemd/user/linkv.service"

systemctl --user disable --now linkv.service 2>/dev/null || true
rm -f "$UNIT"
systemctl --user daemon-reload
echo "service removed"

if [ -x .venv/bin/linkv ]; then
    .venv/bin/linkv hotkey remove || true
fi

if [ "${1:-}" = "--purge" ]; then
    rm -rf "${HOME:?}/.local/share/linkv"
    echo "models and tools removed (~/.local/share/linkv)"
fi
echo "done. To remove linkV completely, also delete this folder."
