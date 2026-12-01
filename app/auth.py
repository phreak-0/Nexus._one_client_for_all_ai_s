import json
import os
import re
import time
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from app.models import PROVIDER_PORTALS, ChatMessage, ProviderId

try:
    import keyring  # type: ignore[import-not-found]
    HAS_KEYRING = True
except Exception:
    keyring = None
    HAS_KEYRING = False

SERVICE_NAME = "NexusM3AIClient"
DATA_DIR = Path.home() / ".nexus_m3"
STORE_PATH = DATA_DIR / "credentials.json"
CHATS_PATH = DATA_DIR / "chats.json"
LEGACY_DIR = DATA_DIR

# Active signed-in Nexus user (set by set_active_user). While a user is active, ALL
# settings, chats and provider API keys live in ~/.nexus_m3/users/<id>/ and keys are
# stored only as ciphertext (vault key derived from the user's password).
_ACTIVE_UID = ""
_VAULT_KEY: Optional[bytes] = None


def set_active_user(uid: str, vault_key: bytes) -> None:
    global DATA_DIR, STORE_PATH, CHATS_PATH, _ACTIVE_UID, _VAULT_KEY
    from app import accounts
    _ACTIVE_UID, _VAULT_KEY = uid, vault_key
    DATA_DIR = accounts.user_dir(uid)
    STORE_PATH = DATA_DIR / "credentials.json"
    CHATS_PATH = DATA_DIR / "chats.json"
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def clear_active_user() -> None:
    global DATA_DIR, STORE_PATH, CHATS_PATH, _ACTIVE_UID, _VAULT_KEY
    _ACTIVE_UID, _VAULT_KEY = "", None
    DATA_DIR = LEGACY_DIR
    STORE_PATH = DATA_DIR / "credentials.json"
    CHATS_PATH = DATA_DIR / "chats.json"


def active_user_id() -> str:
    return _ACTIVE_UID


def migrate_legacy_data(uid: str, vault_key: bytes) -> bool:
    """First account only: adopt the pre-login chats/settings and encrypt any plaintext API keys."""
    from app import accounts
    old_store, old_chats = LEGACY_DIR / "credentials.json", LEGACY_DIR / "chats.json"
    udir = accounts.user_dir(uid)
    udir.mkdir(parents=True, exist_ok=True)
    moved = False
    try:
        if old_chats.exists() and not (udir / "chats.json").exists():
            old_chats.replace(udir / "chats.json")
            moved = True
        if old_store.exists() and not (udir / "credentials.json").exists():
            legacy = json.loads(old_store.read_text(encoding="utf-8"))
            new: Dict[str, str] = {}
            for k, v in legacy.items():
                if k.startswith("_cfg_"):
                    new[k] = v
                elif isinstance(v, str) and v:
                    new[f"_vault_{k}"] = accounts.encrypt(vault_key, v)
            (udir / "credentials.json").write_text(json.dumps(new, indent=2), encoding="utf-8")
            os.chmod(udir / "credentials.json", 0o600)
            old_store.unlink()  # plaintext keys no longer left on disk
            moved = True
    except Exception:
        return False
    if HAS_KEYRING and keyring is not None:
        for pid in ("gemini", "ai_studio", "claude", "chatgpt", "local"):
            try:
                val = keyring.get_password(SERVICE_NAME, f"api_key_{pid}")
                if val:
                    store_path = udir / "credentials.json"
                    cur = json.loads(store_path.read_text(encoding="utf-8")) if store_path.exists() else {}
                    cur.setdefault(f"_vault_{pid}", accounts.encrypt(vault_key, val))
                    store_path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
                    os.chmod(store_path, 0o600)
                    keyring.delete_password(SERVICE_NAME, f"api_key_{pid}")
                    moved = True
            except Exception:
                pass
    return moved


def strip_qt_webengine_ua(raw_ua: str) -> str:
    """Strips QtWebEngine markers while keeping the real embedded Chromium version intact."""
    cleaned = re.sub(r"\s*QtWebEngine/[^\s]+", "", raw_ua or "").strip()
    return cleaned or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    )


def _read_store() -> Dict[str, str]:
    try:
        if STORE_PATH.exists():
            return json.loads(STORE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _write_store(data: Dict[str, str]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except Exception:
        pass
    STORE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(STORE_PATH, 0o600)
    except Exception:
        pass


def validate_api_key_format(provider: str, raw_key: str) -> Tuple[bool, str]:
    key = (raw_key or "").strip()
    if len(key) < 16 or len(key) > 300 or re.search(r"\s", key):
        return False, "API key format looks invalid or incomplete."
    if provider in ("gemini", "ai_studio") and not key.startswith("AIza"):
        return False, "Google Gemini API keys must start with 'AIza'."
    if provider == "claude" and not key.startswith("sk-ant-"):
        return False, "Anthropic Claude API keys must start with 'sk-ant-'."
    if provider == "chatgpt" and not key.startswith("sk-"):
        return False, "OpenAI API keys must start with 'sk-'."
    if provider == "deepseek" and not key.startswith("sk-"):
        return False, "DeepSeek API keys must start with 'sk-'."
    if provider == "grok" and not (key.startswith("xai-") or key.startswith("sk-")):
        return False, "xAI Grok API keys typically start with 'xai-'."
    return True, ""


def mask_api_key(raw_key: str) -> str:
    cleaned = (raw_key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 10:
        return f"{cleaned[:3]}•••"
    return f"{cleaned[:6]}••••{cleaned[-4:]}"


def save_provider_key(provider: ProviderId, key: str) -> None:
    cleaned = key.strip()
    if _ACTIVE_UID and _VAULT_KEY:
        from app import accounts
        store = _read_store()
        if cleaned:
            store[f"_vault_{provider}"] = accounts.encrypt(_VAULT_KEY, cleaned)
        else:
            store.pop(f"_vault_{provider}", None)
        store.pop(provider, None)  # never keep a plaintext copy
        _write_store(store)
        return
    if HAS_KEYRING and keyring is not None:
        try:
            if cleaned:
                keyring.set_password(SERVICE_NAME, f"api_key_{provider}", cleaned)
            else:
                try:
                    keyring.delete_password(SERVICE_NAME, f"api_key_{provider}")
                except Exception:
                    pass
        except Exception:
            pass

    store = _read_store()
    if cleaned:
        store[provider] = cleaned
    else:
        store.pop(provider, None)
    _write_store(store)


def load_provider_key(provider: ProviderId) -> str:
    if _ACTIVE_UID and _VAULT_KEY:
        from app import accounts
        token = _read_store().get(f"_vault_{provider}", "")
        return accounts.decrypt(_VAULT_KEY, token) if token else ""
    if HAS_KEYRING and keyring is not None:
        try:
            val = keyring.get_password(SERVICE_NAME, f"api_key_{provider}")
            if val:
                return val
        except Exception:
            pass
    return _read_store().get(provider, "")


def save_setting_value(key: str, value: str) -> None:
    store = _read_store()
    store[f"_cfg_{key}"] = value
    _write_store(store)


def load_setting_value(key: str, default: str = "") -> str:
    return _read_store().get(f"_cfg_{key}", default)


def save_provider_auth_session(
    ai_provider: str, session: Dict[str, str], token: str = ""
) -> None:
    payload = json.dumps(session)
    if HAS_KEYRING and keyring is not None:
        try:
            keyring.set_password(SERVICE_NAME, f"session_user_{ai_provider}", payload)
            if token:
                keyring.set_password(SERVICE_NAME, f"session_token_{ai_provider}", token)
        except Exception:
            pass
    save_setting_value(f"session_user_{ai_provider}", payload)
    save_setting_value(f"signed_in_{ai_provider}", "1")
    if session.get("email"):
        save_setting_value(f"account_label_{ai_provider}", session["email"])
    if session.get("name") and not load_setting_value("user_display_name", ""):
        save_setting_value("user_display_name", session["name"])


def load_provider_auth_session(ai_provider: str) -> Optional[Dict[str, str]]:
    if HAS_KEYRING and keyring is not None:
        try:
            raw = keyring.get_password(SERVICE_NAME, f"session_user_{ai_provider}")
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict) and (data.get("email") or data.get("label")):
                    return data
        except Exception:
            pass
    raw = load_setting_value(f"session_user_{ai_provider}", "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) and (data.get("email") or data.get("label")) else None
    except Exception:
        return None


def load_all_provider_auth_sessions() -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for pid in ("gemini", "ai_studio", "claude", "chatgpt"):
        sess = load_provider_auth_session(pid)
        if sess:
            out[pid] = sess
    return out


def clear_provider_auth_session(ai_provider: str) -> None:
    if HAS_KEYRING and keyring is not None:
        for k in (f"session_user_{ai_provider}", f"session_token_{ai_provider}"):
            try:
                keyring.delete_password(SERVICE_NAME, k)
            except Exception:
                pass
    save_setting_value(f"session_user_{ai_provider}", "")
    save_setting_value(f"signed_in_{ai_provider}", "")
    save_setting_value(f"account_label_{ai_provider}", "")


def open_default_browser_signin(provider: ProviderId, open_keys_page: bool = True) -> str:
    portal = PROVIDER_PORTALS[provider]
    target = portal["keys_url"] if open_keys_page else portal["login_url"]
    webbrowser.open(target, new=2)
    return target


def load_chat_history() -> List[Dict[str, object]]:
    """Loads persisted conversations sorted chronologically (newest updated first)."""
    try:
        if CHATS_PATH.exists():
            raw = json.loads(CHATS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                raw.sort(key=lambda c: float(c.get("updated_at", 0) or 0), reverse=True)
                return raw
    except Exception:
        pass
    return []


def save_chat_history(
    conversations: Dict[str, List[ChatMessage]],
    titles: Dict[str, str],
    providers: Dict[str, str],
    updated_at_map: Dict[str, float],
) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    records: List[Dict[str, object]] = []
    for cid, msgs in conversations.items():
        if not msgs and len(conversations) > 1:
            continue
        ser_msgs: List[Dict[str, object]] = []
        for m in msgs:
            ser_msgs.append(
                {
                    "role": m.role,
                    "content": m.content,
                    "model_id": m.model_id,
                    "provider": m.provider,
                    "tokens_used": m.tokens_used,
                    "handoff_note": m.handoff_note,
                    "route_reason": m.route_reason,
                    "image_b64": m.image_b64,
                    "image_prompt": m.image_prompt,
                    "timestamp": m.timestamp or time.time(),
                    "duration_ms": m.duration_ms,
                    "process_steps": m.process_steps,
                }
            )
        records.append(
            {
                "id": cid,
                "title": titles.get(cid, "New chat"),
                "provider": providers.get(cid, ""),
                "updated_at": float(updated_at_map.get(cid, time.time())),
                "messages": ser_msgs,
            }
        )
    records.sort(key=lambda r: float(r.get("updated_at", 0) or 0), reverse=True)
    CHATS_PATH.write_text(json.dumps(records, indent=2), encoding="utf-8")
    try:
        os.chmod(CHATS_PATH, 0o600)
    except Exception:
        pass
