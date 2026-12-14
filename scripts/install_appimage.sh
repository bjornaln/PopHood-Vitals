#!/usr/bin/env bash
#
# Install the built AppImage for the current user:
#   ~/Applications/PopHood-Vitals-x86_64.AppImage
#   ~/.local/share/icons/hicolor/512x512/apps/pophood-vitals.png
#   ~/.local/share/applications/pophood-vitals.desktop
#
# Re-run after rebuilding to update the installed copy.
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/dist/PopHood-Vitals-x86_64.AppImage"
APP_DIR="$HOME/Applications"
DEST="$APP_DIR/$(basename "$SRC")"
ICON_DIR="$HOME/.local/share/icons/hicolor/512x512/apps"
DESKTOP_DIR="$HOME/.local/share/applications"
DESKTOP="$DESKTOP_DIR/pophood-vitals.desktop"

[ -x "$SRC" ] || { echo "error: $SRC not found; run scripts/build_appimage.sh first" >&2; exit 1; }

mkdir -p "$APP_DIR" "$ICON_DIR" "$DESKTOP_DIR"
install -m 755 "$SRC" "$DEST"
install -m 644 "$ROOT/assets/pophood-vitals.png" "$ICON_DIR/pophood-vitals.png"

cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=PopHood Vitals
Comment=Hardware & System Dashboard
Exec=$DEST
Icon=pophood-vitals
Categories=System;Monitor;
Keywords=hardware;system;monitor;sensors;dashboard;
Terminal=false
StartupWMClass=pophood-vitals
EOF
chmod 644 "$DESKTOP"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
fi

printf 'Installed:\n  %s\n  %s\n  %s\n' "$DEST" "$ICON_DIR/pophood-vitals.png" "$DESKTOP"
