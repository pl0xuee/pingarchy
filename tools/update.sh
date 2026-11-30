#!/usr/bin/env bash
# Update Pingarchy to the latest version, then restart the shell so the new
# code loads (Qt keeps compiled QML cached, so a plugin rescan is not enough).
# Run from the panel's "Update" action in a floating terminal, or by hand.
set -uo pipefail

id="pl0xuee.pingarchy"
repo="https://github.com/pl0xuee/pingarchy.git"
dir="$HOME/.config/omarchy/plugins/$id"

if [[ ! -d "$dir/.git" ]]; then
  echo "This copy of Pingarchy was not installed with 'omarchy plugin add',"
  echo "so it cannot update itself. Reinstall it once with:"
  echo
  echo "  omarchy plugin remove $id --yes"
  echo "  omarchy plugin add $repo --enable"
  exit 1
fi

before=$(git -C "$dir" rev-parse --short HEAD 2>/dev/null || echo "?")
echo "Updating Pingarchy…"
omarchy plugin update "$id" --yes || exit $?
after=$(git -C "$dir" rev-parse --short HEAD 2>/dev/null || echo "?")

if [[ "$before" == "$after" ]]; then
  echo "Pingarchy is already up to date."
  exit 0
fi

version=$(jq -r '.version // "?"' "$dir/manifest.json" 2>/dev/null || echo "?")
echo "Updated to $version. Restarting the shell…"
omarchy restart shell
