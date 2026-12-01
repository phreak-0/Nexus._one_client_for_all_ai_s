#!/usr/bin/env bash
# Builds NexusM3-x86_64.AppImage. Run on Linux (CachyOS/Arch, Ubuntu, ...), needs python3, wget and internet.
set -euo pipefail
cd "$(dirname "$0")"

python3 -m venv .venv-build
. .venv-build/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

pyinstaller --noconfirm --clean --windowed --onedir --name NexusM3 \
  --hidden-import PySide6.QtWebEngineWidgets --hidden-import PySide6.QtWebEngineCore \
  --hidden-import keyring.backends.SecretService main.py

rm -rf AppDir
mkdir -p AppDir/usr/bin
cp -r dist/NexusM3/* AppDir/usr/bin/

# 256px icon drawn with Qt (no extra tools needed)
QT_QPA_PLATFORM=offscreen python - <<'PY'
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QColor, QFont
from PySide6.QtCore import Qt, QRectF
app = QGuiApplication([])
img = QImage(256, 256, QImage.Format.Format_ARGB32); img.fill(Qt.GlobalColor.transparent)
p = QPainter(img); p.setRenderHint(QPainter.RenderHint.Antialiasing)
p.setBrush(QColor("#3B82F6")); p.setPen(Qt.PenStyle.NoPen); p.drawRoundedRect(QRectF(8, 8, 240, 240), 56, 56)
p.setPen(QColor("white")); f = QFont("Sans", 130); f.setBold(True); p.setFont(f)
p.drawText(QRectF(0, 0, 256, 256), Qt.AlignmentFlag.AlignCenter, "N"); p.end()
img.save("AppDir/nexusm3.png")
PY

cat > AppDir/nexusm3.desktop <<'DESK'
[Desktop Entry]
Type=Application
Name=Nexus M3
Exec=NexusM3
Icon=nexusm3
Categories=Utility;Network;
Terminal=false
DESK

cat > AppDir/AppRun <<'RUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
export QTWEBENGINE_DISABLE_SANDBOX=1   # Chromium's sandbox cannot run from inside an AppImage mount
exec "$HERE/usr/bin/NexusM3" "$@"
RUN
chmod +x AppDir/AppRun

[ -f appimagetool ] || {
  wget -q -O appimagetool https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x appimagetool
}
ARCH=x86_64 ./appimagetool --appimage-extract-and-run AppDir NexusM3-x86_64.AppImage
echo "Done: $(pwd)/NexusM3-x86_64.AppImage"
