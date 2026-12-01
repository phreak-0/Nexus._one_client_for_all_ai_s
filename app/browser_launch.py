"""Opens sites in the user's real Chromium-based browser as a standalone app window.

Google refuses sign-in inside embedded web views ("This browser or app may not be secure"), so AI Studio is opened
in the user's own Chrome/Chromium/Brave/Edge, where their normal Google login already works.
"""
import os
import shutil
import subprocess
import webbrowser
from pathlib import Path
from typing import Optional, Tuple

LINUX_BROWSERS = ["google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "brave-browser",
                  "brave", "microsoft-edge-stable", "microsoft-edge", "vivaldi", "vivaldi-stable", "thorium-browser"]


def find_chromium() -> Optional[str]:
    if os.name == "nt":
        roots = [os.environ.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rels = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
        for root in roots:
            for rel in rels:
                p = Path(root) / rel
                if root and p.exists():
                    return str(p)
        return None
    for name in LINUX_BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"):
        if Path(p).exists():
            return p
    return None


def open_app_window(url: str) -> Tuple[bool, str]:
    browser = find_chromium()
    try:
        if browser:
            subprocess.Popen([browser, f"--app={url}", "--new-window"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Opened in {Path(browser).name} as an app window."
        webbrowser.open(url)
        return True, "Opened in your default browser (no Chromium-based browser found for app-window mode)."
    except Exception as exc:
        return False, f"Could not open the browser: {exc}"
