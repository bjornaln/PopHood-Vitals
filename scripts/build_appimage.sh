#!/usr/bin/env bash
#
# Build a self-contained PopHood Vitals AppImage.
#
# The bundle ships a portable CPython (built against glibc 2.17), PySide6/Qt,
# and psutil. Only the Qt 6.12 wheels set the real floor: glibc 2.34, i.e.
# Ubuntu 22.04+, Debian 12+, Fedora 35+.
#
# System tools (lsblk, lspci, lsusb, smartctl) are intentionally NOT bundled:
# they are read from the host so the hardware data stays accurate.
#
# Usage: scripts/build_appimage.sh
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD="$ROOT/build"
APPDIR="$BUILD/PopHoodVitals.AppDir"
DIST="$ROOT/dist"
OUT="$DIST/PopHood-Vitals-x86_64.AppImage"
SITE="$ROOT/venv/lib/python3.14/site-packages"
TOOL="$BUILD/appimagetool-x86_64.AppImage"
TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"

# Portable CPython from https://github.com/astral-sh/python-build-standalone
# Pinned for reproducibility; update both values together.
PBS_TAG="20261211"
PBS_VER="3.14.11"
PBS_PYVER="3.14"
PBS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PBS_TAG}/cpython-${PBS_VER}%2B${PBS_TAG}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PBS_DIR="$BUILD/python-standalone"

step() { printf '\n==> %s\n' "$1"; }

[ -d "$SITE/PySide6" ] || { echo "error: PySide6 missing from $SITE (create the venv first)" >&2; exit 1; }

step "Preparing portable Python $PBS_VER"
if [ ! -x "$PBS_DIR/bin/python$PBS_PYVER" ]; then
    curl -L --fail --retry 3 -o "$BUILD/python-standalone.tar.gz" "$PBS_URL"
    rm -rf "$PBS_DIR"
    mkdir -p "$PBS_DIR"
    tar -xzf "$BUILD/python-standalone.tar.gz" -C "$PBS_DIR" --strip-components=1
fi
"$PBS_DIR/bin/python$PBS_PYVER" -c 'import sys; print("bundled runtime:", sys.version.split()[0])'

step "Preparing $APPDIR"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/pophood-vitals"
cp -a "$PBS_DIR"/. "$APPDIR/usr/"

SITE_DST="$APPDIR/usr/lib/python$PBS_PYVER/site-packages"
mkdir -p "$SITE_DST"

step "Bundling PySide6, shiboken6, psutil"
cp -a "$SITE/PySide6" "$SITE/shiboken6" "$SITE/psutil" "$SITE_DST/"
cp -a "$SITE"/pyside6*dist-info "$SITE"/shiboken6*dist-info \
      "$SITE"/psutil*dist-info "$SITE_DST/"

step "Trimming unused Python and Qt pieces"
# Interpreter bits an app bundle never needs.
rm -rf "$APPDIR/usr/include" "$APPDIR/usr/share/man" "$APPDIR/usr/lib/pkgconfig" \
       "$APPDIR"/usr/bin/pip* "$APPDIR"/usr/bin/idle3* "$APPDIR"/usr/bin/pydoc3* \
       "$APPDIR"/usr/bin/python3-config "$APPDIR"/usr/bin/python3.14-config
for mod in test idlelib ensurepip venv turtledemo tkinter pydoc_data lib2to3; do
    rm -rf "$APPDIR/usr/lib/python$PBS_PYVER/$mod"
done

# WebEngine, PDF, QML/Quick, Multimedia, 3D, Designer and friends are never
# imported by the app; dropping them saves roughly 300 MB.
PS="$SITE_DST/PySide6"
rm -rf "$PS"/Qt/qml "$PS"/Qt/translations "$PS"/Qt/libexec \
       "$PS"/Qt/metatypes "$PS"/Qt/resources \
       "$PS"/assistant "$PS"/designer "$PS"/linguist "$PS"/lupdate \
       "$PS"/lrelease "$PS"/qmlls "$PS"/qmlformat "$PS"/qmlscene
rm -rf "$PS"/Qt/plugins/{designer,webview,multimedia,qmltooling,sceneparsers,geometryloaders,assetimporters,canbus,geoservices,position,sensors,texttospeech,egldeviceintegrations,renderers,renderplugins}
rm -f  "$PS"/Qt/lib/libQt6WebEngine* "$PS"/Qt/lib/libQt6Pdf* \
       "$PS"/Qt/lib/libQt6Quick* "$PS"/Qt/lib/libQt6Qml* \
       "$PS"/Qt/lib/libQt6Multimedia* "$PS"/Qt/lib/libQt6SpatialAudio* \
       "$PS"/Qt/lib/libQt6TextToSpeech* "$PS"/Qt/lib/libQt6Designer* \
       "$PS"/Qt/lib/libQt6Help* "$PS"/Qt/lib/libQt6UiTools* \
       "$PS"/Qt/lib/libQt6Test* "$PS"/Qt/lib/libQt6WebChannel* \
       "$PS"/Qt/lib/libQt6WebSockets* "$PS"/Qt/lib/libav* "$PS"/Qt/lib/libsw* \
       "$PS"/libpyside6qml.abi3.so.* \
       "$PS"/Qt3D*.abi3.so "$PS"/QtQuick*.abi3.so "$PS"/QtQml*.abi3.so \
       "$PS"/QtMultimedia*.abi3.so "$PS"/QtPdf*.abi3.so \
       "$PS"/QtDesigner*.abi3.so "$PS"/QtHelp*.abi3.so "$PS"/QtTest*.abi3.so
# Type stubs and PySide6's build/dev tools are not needed at runtime.
rm -f  "$PS"/*.pyi
find   "$PS" -maxdepth 1 -type f -perm -u+x ! -name '*.so*' -delete

step "Adding application files"
cp "$ROOT/app.py" "$APPDIR/usr/share/pophood-vitals/"
cp "$ROOT/assets/pophood-vitals.png" "$APPDIR/usr/share/pophood-vitals/"
cp "$ROOT/assets/pophood-vitals.png" "$APPDIR/pophood-vitals.png"
cp "$ROOT/assets/pophood-vitals.svg" "$APPDIR/pophood-vitals.svg"

cat > "$APPDIR/pophood-vitals.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=PopHood Vitals
Comment=Hardware & System Dashboard
Exec=PopHoodVitals
Icon=pophood-vitals
Categories=System;Monitor;
Keywords=hardware;system;monitor;sensors;dashboard;
Terminal=false
StartupWMClass=pophood-vitals
X-AppImage-Version=1.0.0
EOF

cat > "$APPDIR/AppRun" <<EOF
#!/bin/sh
HERE="\$(dirname "\$(readlink -f "\$0")")"
export PYTHONHOME="\$HERE/usr"
export PYTHONNOUSERSITE=1
export LD_LIBRARY_PATH="\$HERE/usr/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
# Keep the host's Qt from hijacking the bundled plugins.
unset QT_PLUGIN_PATH QT_QPA_PLATFORM_PLUGIN_PATH QT_QPA_FONTDIR
exec "\$HERE/usr/bin/python$PBS_PYVER" -s "\$HERE/usr/share/pophood-vitals/app.py" "\$@"
EOF
chmod +x "$APPDIR/AppRun"

step "Downloading appimagetool (if needed)"
if [ ! -x "$TOOL" ]; then
    curl -L --fail --retry 3 -o "$TOOL" "$TOOL_URL"
    chmod +x "$TOOL"
fi

step "Packing AppImage"
mkdir -p "$DIST"
rm -f "$OUT"
# Make sure every bundled file is readable by any user, not just the builder.
chmod -R a+rX "$APPDIR"
# APPIMAGE_EXTRACT_AND_RUN avoids requiring FUSE while building.
APPIMAGE_EXTRACT_AND_RUN=1 ARCH=x86_64 "$TOOL" --no-appstream "$APPDIR" "$OUT"

step "Done"
ls -lh "$OUT"
printf 'Run it with: %s\n' "$OUT"
