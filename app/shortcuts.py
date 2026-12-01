"""Creates a Desktop shortcut and a Start-menu / app-launcher entry for the packaged app (.exe or AppImage).

Runs in the background at start-up, only for the packaged builds (PyInstaller exe or AppImage). It is repeated when
the app file has moved, so shortcuts keep working. Nothing is created when running from source (python main.py).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from app.auth import load_setting_value, save_setting_value

APP_NAME = "Nexus M3"


def packaged_target() -> Optional[str]:
    """Path of the file a shortcut should launch, or None when running from source."""
    appimage = os.environ.get("APPIMAGE")
    if appimage and os.path.exists(appimage):
        return appimage
    if getattr(sys, "frozen", False):
        return sys.executable
    return None


def _windows(target: str) -> List[str]:
    made: List[str] = []
    workdir = os.path.dirname(target)
    ps = (
        "$sh=New-Object -ComObject WScript.Shell;"
        "$desk=[Environment]::GetFolderPath('Desktop');"
        "$menu=Join-Path ([Environment]::GetFolderPath('Programs')) '';"
        "foreach($d in @($desk,$menu)){"
        "$p=Join-Path $d '%(name)s.lnk';"
        "$s=$sh.CreateShortcut($p);$s.TargetPath='%(t)s';$s.WorkingDirectory='%(w)s';"
        "$s.Description='%(name)s';$s.IconLocation='%(t)s,0';$s.Save();Write-Output $p}"
    ) % {"name": APP_NAME, "t": target.replace("'", "''"), "w": workdir.replace("'", "''")}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture_output=True, text=True, timeout=40, creationflags=flags, check=False,
    )
    made = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().endswith(".lnk")]
    if not made:
        raise RuntimeError((res.stderr or "PowerShell created no shortcut")[:200])
    return made


def _desktop_dir() -> Path:
    try:
        out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5, check=False).stdout.strip()
        if out and os.path.isdir(out):
            return Path(out)
    except Exception:
        pass
    return Path.home() / "Desktop"


def _make_icon(path: Path) -> bool:
    """Draws a simple 256px icon with Qt (already loaded by the app)."""
    try:
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QFont, QImage, QPainter

        img = QImage(256, 256, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor("#3B82F6"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(8, 8, 240, 240), 56, 56)
        p.setPen(QColor("white"))
        f = QFont("Sans", 130)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 256, 256), Qt.AlignmentFlag.AlignCenter, "N")
        p.end()
        path.parent.mkdir(parents=True, exist_ok=True)
        return bool(img.save(str(path)))
    except Exception:
        return False


def _linux(target: str) -> List[str]:
    home = Path.home()
    icon = home / ".local" / "share" / "icons" / "nexusm3.png"
    icon_ref = str(icon) if (icon.exists() or _make_icon(icon)) else "applications-internet"
    quoted = '"' + target.replace('"', '\\"') + '"'
    body = (
        "[Desktop Entry]\nType=Application\nVersion=1.0\n"
        f"Name={APP_NAME}\nComment=ChatGPT, Claude and Gemini in one chat\n"
        f"Exec={quoted} %U\nIcon={icon_ref}\nTerminal=false\nCategories=Network;Utility;\n"
        "StartupNotify=true\n"
    )
    made: List[str] = []
    apps = home / ".local" / "share" / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    launcher = apps / "nexusm3.desktop"
    launcher.write_text(body, encoding="utf-8")
    launcher.chmod(0o755)
    made.append(str(launcher))
    desk = _desktop_dir()
    if desk.is_dir():
        icon_file = desk / f"{APP_NAME}.desktop"
        icon_file.write_text(body, encoding="utf-8")
        icon_file.chmod(0o755)
        try:  # lets GNOME/KDE launch it without the "untrusted launcher" prompt
            subprocess.run(["gio", "set", str(icon_file), "metadata::trusted", "true"], capture_output=True, timeout=5, check=False)
        except Exception:
            pass
        made.append(str(icon_file))
    try:
        subprocess.run(["update-desktop-database", str(apps)], capture_output=True, timeout=10, check=False)
    except Exception:
        pass
    return made


def create_shortcuts(force: bool = False) -> List[str]:
    """Returns the shortcut files created (empty when nothing to do). Safe to call from a background thread."""
    target = packaged_target()
    if not target:
        return []
    if not force and load_setting_value("shortcut_target", "") == target and load_setting_value("shortcuts_off", "") != "1":
        return []
    if not force and load_setting_value("shortcuts_off", "") == "1":
        return []
    made = _windows(target) if os.name == "nt" else _linux(target)
    save_setting_value("shortcut_target", target)
    return made
