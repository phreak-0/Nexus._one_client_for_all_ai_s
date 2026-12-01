import os
import sys

os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--disable-blink-features=AutomationControlled",
)

try:
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError:
    print(
        "PySide6 is not installed in this Python environment.\n"
        "Run the following command inside the project folder:\n\n"
        "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python main.py\n"
    )
    raise SystemExit(1)

from app import accounts, auth
from app.cli_auth import ensure_first_launch_clis_async


def _restore_session() -> None:
    """No sign-in screen at startup. Only a 'keep me signed in' session is restored; otherwise Nexus opens as a guest
    (local profile). Signing in/out happens in Settings."""
    sess = accounts.remembered_session()
    if sess:
        auth.set_active_user(*sess)


def main() -> int:
    ensure_first_launch_clis_async()
    try:  # QtWebEngine (the Puter bridge) must be imported / flagged before the QApplication exists
        from PySide6.QtCore import QCoreApplication, Qt

        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        from PySide6 import QtWebEngineWidgets  # noqa: F401
    except Exception:
        pass
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("Nexus M3")
    app.setOrganizationName("NexusM3")
    from app.ui.main_window import NexusMainWindow

    while True:
        _restore_session()
        window = NexusMainWindow()
        window.show()
        code = app.exec()
        if not getattr(window, "relaunch_requested", False):
            return code


if __name__ == "__main__":
    raise SystemExit(main())
