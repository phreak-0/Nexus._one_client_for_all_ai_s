"""Local Nexus accounts: email + password sign-in for THIS app only.

* Passwords are never stored. Only a scrypt hash (per-user random salt) is kept.
* A second, independent scrypt-derived key encrypts each user's provider API keys
  (Fernet / AES-128-CBC + HMAC). It exists only in memory while signed in, so the
  keys cannot be read from disk without the password.
* Nothing here talks to the network and nothing ever sends credentials to
  Gemini / Claude / ChatGPT / DeepSeek: providers are reached with API keys or
  with the user's own official-CLI sessions.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

try:
    from cryptography.fernet import Fernet, InvalidToken
    HAS_CRYPTO = True
except Exception:  # pragma: no cover
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment,misc]
    HAS_CRYPTO = False

try:
    import keyring  # type: ignore[import-not-found]
except Exception:
    keyring = None

ROOT = Path.home() / ".nexus_m3"
ACCOUNTS_PATH = ROOT / "accounts.json"
USERS_DIR = ROOT / "users"
KEYRING_SERVICE = "NexusM3Vault"

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSWORD = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


class AccountError(Exception):
    pass


def _scrypt(password: str, salt: bytes, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=64, maxmem=128 * 1024 * 1024
    )


def _load() -> Dict[str, object]:
    try:
        if ACCOUNTS_PATH.exists():
            data = json.loads(ACCOUNTS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
    except Exception:
        pass
    return {"users": {}}


def _save(data: Dict[str, object]) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(ROOT, 0o700)
    except Exception:
        pass
    tmp = ACCOUNTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, ACCOUNTS_PATH)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def has_accounts() -> bool:
    return bool(_load()["users"])


def last_email() -> str:
    return str(_load().get("last_email", ""))


def user_dir(uid: str) -> Path:
    return USERS_DIR / uid


def _vault_key_from(derived: bytes) -> bytes:
    # bytes 0..31 = password verifier, bytes 32..63 = vault key (independent halves)
    return base64.urlsafe_b64encode(derived[32:64])


def password_problem(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        return f"Password must be at least {MIN_PASSWORD} characters."
    if password.lower() == password and not re.search(r"\d", password):
        return "Add a number or an uppercase letter to your password."
    return ""


def create_account(email: str, password: str, name: str = "") -> Tuple[str, bytes]:
    if not HAS_CRYPTO:
        raise AccountError("The 'cryptography' package is required for encrypted key storage. Run: pip install cryptography")
    email = normalize_email(email)
    if not EMAIL_RE.match(email):
        raise AccountError("Enter a valid email address.")
    problem = password_problem(password)
    if problem:
        raise AccountError(problem)
    data = _load()
    users: Dict[str, Dict[str, object]] = data["users"]  # type: ignore[assignment]
    if any(u.get("email") == email for u in users.values()):
        raise AccountError("An account with this email already exists. Sign in instead.")
    salt = secrets.token_bytes(16)
    derived = _scrypt(password, salt)
    uid = secrets.token_hex(8)
    users[uid] = {
        "email": email,
        "name": (name or email.split("@")[0]).strip(),
        "kdf": "scrypt",
        "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
        "salt": base64.b64encode(salt).decode(),
        "verifier": base64.b64encode(hashlib.sha256(derived[:32]).digest()).decode(),
        "created": time.time(),
        "failed": 0,
        "locked_until": 0,
    }
    data["last_email"] = email
    _save(data)
    udir = user_dir(uid)
    udir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(udir, 0o700)
    except Exception:
        pass
    return uid, _vault_key_from(derived)


def sign_in(email: str, password: str) -> Tuple[str, bytes]:
    email = normalize_email(email)
    data = _load()
    users: Dict[str, Dict[str, object]] = data["users"]  # type: ignore[assignment]
    uid = next((k for k, u in users.items() if u.get("email") == email), "")
    generic = AccountError("Incorrect email or password.")
    if not uid:
        _scrypt(password, b"\0" * 16)  # keep timing similar for unknown emails
        raise generic
    u = users[uid]
    now = time.time()
    if float(u.get("locked_until", 0) or 0) > now:
        wait = int(float(u["locked_until"]) - now) + 1  # type: ignore[arg-type]
        raise AccountError(f"Too many attempts. Try again in {wait}s.")
    salt = base64.b64decode(str(u["salt"]))
    derived = _scrypt(password, salt, int(u.get("n", SCRYPT_N)), int(u.get("r", SCRYPT_R)), int(u.get("p", SCRYPT_P)))  # type: ignore[arg-type]
    ok = hmac.compare_digest(
        hashlib.sha256(derived[:32]).digest(), base64.b64decode(str(u["verifier"]))
    )
    if not ok:
        u["failed"] = int(u.get("failed", 0) or 0) + 1  # type: ignore[arg-type]
        if int(u["failed"]) >= 5:  # type: ignore[arg-type]
            u["locked_until"] = now + min(300, 15 * 2 ** (int(u["failed"]) - 5))  # type: ignore[arg-type]
        _save(data)
        raise generic
    u["failed"] = 0
    u["locked_until"] = 0
    data["last_email"] = email
    _save(data)
    return uid, _vault_key_from(derived)


def profile(uid: str) -> Dict[str, object]:
    u = _load()["users"].get(uid, {})  # type: ignore[union-attr]
    return {"email": u.get("email", ""), "name": u.get("name", "")}


def change_password(uid: str, old: str, new: str) -> bytes:
    """Re-keys the account. Returns the new vault key; caller must re-encrypt its vault."""
    data = _load()
    users: Dict[str, Dict[str, object]] = data["users"]  # type: ignore[assignment]
    u = users.get(uid)
    if not u:
        raise AccountError("Account not found.")
    sign_in(str(u["email"]), old)
    problem = password_problem(new)
    if problem:
        raise AccountError(problem)
    salt = secrets.token_bytes(16)
    derived = _scrypt(new, salt)
    u["salt"] = base64.b64encode(salt).decode()
    u["verifier"] = base64.b64encode(hashlib.sha256(derived[:32]).digest()).decode()
    u["n"], u["r"], u["p"] = SCRYPT_N, SCRYPT_R, SCRYPT_P
    _save(data)
    return _vault_key_from(derived)


def delete_account(uid: str) -> None:
    data = _load()
    data["users"].pop(uid, None)  # type: ignore[union-attr]
    _save(data)
    shutil.rmtree(user_dir(uid), ignore_errors=True)
    forget_remembered(uid)


# ---- encrypted vault -------------------------------------------------------

def encrypt(vault_key: bytes, plaintext: str) -> str:
    if not HAS_CRYPTO:
        raise AccountError("The 'cryptography' package is required to store API keys securely.")
    return Fernet(vault_key).encrypt(plaintext.encode("utf-8")).decode("ascii")  # type: ignore[misc]


def decrypt(vault_key: bytes, token: str) -> str:
    if not HAS_CRYPTO:
        return ""
    try:
        return Fernet(vault_key).decrypt(token.encode("ascii")).decode("utf-8")  # type: ignore[misc]
    except (InvalidToken, ValueError):
        return ""


# ---- optional "keep me signed in" (vault key held by the OS keychain) -----

def remember_available() -> bool:
    return keyring is not None


def remember(uid: str, vault_key: bytes) -> bool:
    if keyring is None:
        return False
    try:
        keyring.set_password(KEYRING_SERVICE, uid, vault_key.decode("ascii"))
        data = _load()
        data["remembered_uid"] = uid
        _save(data)
        return True
    except Exception:
        return False


def forget_remembered(uid: Optional[str] = None) -> None:
    data = _load()
    target = uid or str(data.get("remembered_uid", ""))
    if keyring is not None and target:
        try:
            keyring.delete_password(KEYRING_SERVICE, target)
        except Exception:
            pass
    if data.get("remembered_uid") and (uid is None or data.get("remembered_uid") == uid):
        data.pop("remembered_uid", None)
        _save(data)


def remembered_session() -> Optional[Tuple[str, bytes]]:
    if keyring is None:
        return None
    data = _load()
    uid = str(data.get("remembered_uid", ""))
    if not uid or uid not in data["users"]:  # type: ignore[operator]
        return None
    try:
        key = keyring.get_password(KEYRING_SERVICE, uid)
    except Exception:
        return None
    return (uid, key.encode("ascii")) if key else None
