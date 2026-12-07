#!/bin/bash
# Builds Condenser.app on this Mac and puts it in Applications.
# Double-click it, or run:  bash "Build Condenser.command"
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"

say() { printf '\n\033[1;33m==> %s\033[0m\n' "$1"; }
fail() { printf '\n\033[1;31mBuild failed: %s\033[0m\n' "$1"; read -r -p "Press Return to close."; exit 1; }
trap 'fail "see the messages above"' ERR

xattr -dr com.apple.quarantine "$HERE" 2>/dev/null || true

say "1/4  Getting uv (a small Python installer from astral.sh)"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

say "2/4  Setting up Python 3.12 and the parts Condenser needs"
uv venv --python 3.12 --quiet "$HERE/.venv"
# shellcheck disable=SC1091
source "$HERE/.venv/bin/activate"
uv pip install --quiet -r "$HERE/requirements-mac.txt"
uv pip install --quiet "pillow-heif>=0.20" || echo "(iPhone HEIC photos won't be supported on this Mac, everything else will.)"

say "3/4  Building Condenser.app (a minute or two)"
rm -rf "$HERE/build" "$HERE/dist"
pyinstaller --noconfirm --log-level WARN --distpath "$HERE/dist" --workpath "$HERE/build/work" "$HERE/Condenser-mac.spec"
xattr -cr "$HERE/dist/Condenser.app" 2>/dev/null || true

say "4/4  Installing"
DEST="/Applications"
if [ ! -w "$DEST" ]; then DEST="$HOME/Applications"; mkdir -p "$DEST"; fi
rm -rf "$DEST/Condenser.app"
ditto "$HERE/dist/Condenser.app" "$DEST/Condenser.app"

# keep a zipped copy next to this script, handy for other Macs with the same chip
ditto -c -k --keepParent "$HERE/dist/Condenser.app" "$HERE/Condenser-$(uname -m).zip"

trap - ERR
printf '\n\033[1;32mDone. Condenser is in %s and opening now.\033[0m\n' "$DEST"
open "$DEST/Condenser.app"
