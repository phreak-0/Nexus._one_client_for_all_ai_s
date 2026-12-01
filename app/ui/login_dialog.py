"""Nexus sign-in / sign-up window (email + password only, local to this app)."""
from typing import Optional, Tuple

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedLayout,
    QVBoxLayout, QWidget,
)

from app import accounts
from app.theme_m3 import get_theme_tokens


class _AuthWorker(QThread):
    """scrypt is deliberately slow (~0.1-0.3s): keep it off the UI thread."""
    done = Signal(bool, str, str, object)  # ok, error, uid, vault_key

    def __init__(self, mode: str, email: str, password: str, name: str = "") -> None:
        super().__init__()
        self.mode, self.email, self.password, self.name = mode, email, password, name

    def run(self) -> None:
        try:
            if self.mode == "signup":
                uid, key = accounts.create_account(self.email, self.password, self.name)
            else:
                uid, key = accounts.sign_in(self.email, self.password)
            self.done.emit(True, "", uid, key)
        except accounts.AccountError as exc:
            self.done.emit(False, str(exc), "", None)
        except Exception as exc:  # unexpected
            self.done.emit(False, f"Could not complete sign-in: {exc}", "", None)


class LoginDialog(QDialog):
    def __init__(self, mode: str = "dark", palette_id: str = "ocean") -> None:
        super().__init__()
        self.setWindowTitle("Nexus M3 - Sign in")
        self.setMinimumWidth(380)
        self.resize(420, 520)
        self.result_session: Optional[Tuple[str, bytes, bool, bool]] = None  # uid, key, remember, is_new
        self._worker: Optional[_AuthWorker] = None
        t = get_theme_tokens(mode, palette_id)
        self.setStyleSheet(
            f"QDialog{{background:{t['surface']};color:{t['text']};}}"
            f"QLabel{{color:{t['text']};}}"
            f"QLineEdit{{background:{t['input_bg']};color:{t['text']};border:1px solid {t['border']};"
            f"border-radius:12px;padding:11px 14px;font-size:14px;}}"
            f"QLineEdit:focus{{border:1px solid {t['primary']};}}"
            f"QPushButton#Primary{{background:{t['primary']};color:{t['on_primary']};border:none;"
            f"border-radius:14px;padding:12px;font-weight:700;font-size:14px;}}"
            f"QPushButton#Primary:disabled{{opacity:.5;background:{t['border']};}}"
            f"QPushButton#Link{{background:transparent;border:none;color:{t['primary']};font-weight:600;}}"
            f"QCheckBox{{color:{t['text']};}}"
        )
        self._muted = t.get("text_muted", t["text"])
        self._error_color = "#ef5350"
        self._is_signup = not accounts.has_accounts()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(34, 34, 34, 28)
        outer.setSpacing(10)

        logo = QLabel("Nexus")
        logo.setStyleSheet("font-size:30px;font-weight:800;")
        outer.addWidget(logo)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.sub.setStyleSheet(f"color:{self._muted};font-size:13px;")
        outer.addWidget(self.sub)
        outer.addSpacing(10)

        self.name_in = QLineEdit()
        self.name_in.setPlaceholderText("Name (optional)")
        self.email_in = QLineEdit(accounts.last_email())
        self.email_in.setPlaceholderText("Email")
        self.email_in.setInputMethodHints(Qt.InputMethodHint.ImhEmailCharactersOnly)
        self.pw_in = QLineEdit()
        self.pw_in.setPlaceholderText("Password")
        self.pw_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw2_in = QLineEdit()
        self.pw2_in.setPlaceholderText("Confirm password")
        self.pw2_in.setEchoMode(QLineEdit.EchoMode.Password)
        for w in (self.name_in, self.email_in, self.pw_in, self.pw2_in):
            outer.addWidget(w)
        self.show_pw = QCheckBox("Show password")
        self.show_pw.toggled.connect(self._toggle_pw)
        outer.addWidget(self.show_pw)
        self.remember = QCheckBox("Keep me signed in on this device")
        self.remember.setVisible(accounts.remember_available())
        outer.addWidget(self.remember)

        self.err = QLabel("")
        self.err.setWordWrap(True)
        self.err.setStyleSheet(f"color:{self._error_color};font-size:12px;")
        outer.addWidget(self.err)

        self.go = QPushButton("")
        self.go.setObjectName("Primary")
        self.go.setDefault(True)
        self.go.clicked.connect(self._submit)
        outer.addWidget(self.go)
        self.switch = QPushButton("")
        self.switch.setObjectName("Link")
        self.switch.clicked.connect(self._toggle_mode)
        outer.addWidget(self.switch, alignment=Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)
        note = QLabel(
            "This account only protects Nexus on this computer. Your password is stored as a salted scrypt hash, "
            "never sent anywhere, and your AI provider API keys are encrypted with it."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{self._muted};font-size:11px;")
        outer.addWidget(note)

        for w in (self.email_in, self.pw_in, self.pw2_in, self.name_in):
            w.returnPressed.connect(self._submit)
        self._apply_mode()

    def _toggle_pw(self, on: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
        self.pw_in.setEchoMode(mode)
        self.pw2_in.setEchoMode(mode)

    def _toggle_mode(self) -> None:
        self._is_signup = not self._is_signup
        self.err.setText("")
        self._apply_mode()

    def _apply_mode(self) -> None:
        s = self._is_signup
        self.sub.setText("Create your Nexus account." if s else "Sign in to your Nexus account.")
        self.go.setText("Create account" if s else "Sign in")
        self.switch.setText("I already have an account" if s else "Create a new account")
        self.name_in.setVisible(s)
        self.pw2_in.setVisible(s)
        self.pw_in.setPlaceholderText("Password (8+ characters)" if s else "Password")
        (self.email_in if not self.email_in.text() else self.pw_in).setFocus()

    def _busy(self, on: bool) -> None:
        for w in (self.go, self.switch, self.email_in, self.pw_in, self.pw2_in, self.name_in):
            w.setEnabled(not on)
        self.go.setText("Please wait..." if on else ("Create account" if self._is_signup else "Sign in"))

    def _submit(self) -> None:
        if self._worker is not None:
            return
        email, pw = self.email_in.text().strip(), self.pw_in.text()
        if not email or not pw:
            self.err.setText("Enter your email and password.")
            return
        if self._is_signup and pw != self.pw2_in.text():
            self.err.setText("Passwords do not match.")
            return
        self.err.setText("")
        self._busy(True)
        self._worker = _AuthWorker("signup" if self._is_signup else "signin", email, pw, self.name_in.text())
        self._worker.done.connect(self._finished)
        self._worker.start()

    def _finished(self, ok: bool, error: str, uid: str, key: object) -> None:
        w, self._worker = self._worker, None
        if w is not None:
            w.wait()
        self._busy(False)
        if not ok:
            self.err.setText(error)
            self.pw_in.selectAll()
            self.pw_in.setFocus()
            return
        self.pw_in.clear()
        self.pw2_in.clear()
        self.result_session = (uid, key, self.remember.isChecked(), self._is_signup)  # type: ignore[assignment]
        self.accept()

    def reject(self) -> None:
        if self._worker is None:
            super().reject()


def run_login_from_settings(parent_win: object, mode: str, palette_id: str) -> bool:
    """Shows the dialog; on success activates the account (migrating pre-login data for the very first one)."""
    from app import auth
    dlg = LoginDialog(mode, palette_id)
    if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result_session:
        return False
    uid, key, remember, is_new = dlg.result_session
    if is_new and len(accounts._load()["users"]) <= 1:  # type: ignore[arg-type]
        auth.migrate_legacy_data(uid, key)
    auth.set_active_user(uid, key)
    if remember:
        accounts.remember(uid, key)
    else:
        accounts.forget_remembered(uid)
    return True
