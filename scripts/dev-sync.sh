#!/usr/bin/env bash
# Copy the working tree into the live Omarchy plugin folder (no symlinks).
#
# The shell hot-reloads the plugin when files change, but Qt keeps compiled
# QML components cached, so edited .qml files can keep running the old code.
# Pass --restart to restart the shell afterwards and load everything fresh.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
dest="${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/pl0xuee.pingarchy"
# A git install (omarchy plugin add) updates itself from GitHub; copying a
# working tree over it would leave local changes that block those updates.
if [[ -d "$dest/.git" && "${1:-}" != "--force" && "${2:-}" != "--force" ]]; then
  echo "dev-sync: $dest is a git install from GitHub; refusing to overwrite it." >&2
  echo "Remove it first (omarchy plugin remove pl0xuee.pingarchy) or pass --force." >&2
  exit 1
fi
mkdir -p "$dest"
rsync -a --delete --exclude .git --exclude design --exclude tests --exclude docs \
  --exclude PLAN.md --exclude scripts --exclude '__pycache__' --exclude '*.pyc' \
  --exclude '.github' "$here/" "$dest/"
echo "installed to $dest"
if [[ "${1:-}" == "--restart" || "${2:-}" == "--restart" ]]; then
  omarchy restart shell
fi
