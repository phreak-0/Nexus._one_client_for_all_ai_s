"""Local usage ledger: counts requests, estimated tokens and seconds per model. Never stores prompts or replies.

Everything here is counted by Nexus itself. The official CLIs, API providers and Puter do not report their remaining
limits to the app, so token numbers are estimates (characters / 4) and "limits" are only what the provider dashboards say.
"""
from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from typing import Dict, List

from app.auth import load_setting_value, save_setting_value

_KEY = "usage_ledger_v1"
_LOCK = threading.Lock()
KEEP_DAYS = 90
GROUPS = ("CLI", "Puter", "API", "Local")


def group_of(model_id: str, provider: str = "") -> str:
    if model_id.startswith("cli:"):
        return "CLI"
    if model_id.startswith("puter:"):
        return "Puter"
    if provider == "local" or model_id.startswith("local:"):
        return "Local"
    return "API"


def _load() -> Dict[str, Dict[str, Dict[str, float]]]:
    try:
        data = json.loads(load_setting_value(_KEY, "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def record(model_id: str, provider: str, chars_in: int, chars_out: int, seconds: float, ok: bool, failover: bool = False) -> None:
    """One call = one record folded into today's per-model totals."""
    try:
        with _LOCK:
            data = _load()
            today = date.today().isoformat()
            row = data.setdefault(today, {}).setdefault(
                model_id, {"n": 0, "ok": 0, "fail": 0, "tin": 0, "tout": 0, "sec": 0.0, "fo": 0, "g": group_of(model_id, provider)}
            )
            row["n"] += 1
            row["ok" if ok else "fail"] += 1
            row["tin"] += max(0, int(chars_in) // 4)
            row["tout"] += max(0, int(chars_out) // 4) if ok else 0
            row["sec"] += max(0.0, float(seconds)) if ok else 0.0
            row["fo"] += 1 if failover else 0
            cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
            for d in [d for d in data if d < cutoff]:
                del data[d]
            save_setting_value(_KEY, json.dumps(data))
    except Exception:
        pass


def reset() -> None:
    save_setting_value(_KEY, "{}")


def summary(days: int = 1) -> Dict[str, float]:
    """Totals for the last `days` days (1 = today)."""
    data = _load()
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    t = {"n": 0, "ok": 0, "fail": 0, "tokens": 0, "sec": 0.0, "fo": 0}
    for d, models in data.items():
        if d < start:
            continue
        for r in models.values():
            t["n"] += r.get("n", 0); t["ok"] += r.get("ok", 0); t["fail"] += r.get("fail", 0)
            t["tokens"] += r.get("tin", 0) + r.get("tout", 0); t["sec"] += r.get("sec", 0.0); t["fo"] += r.get("fo", 0)
    t["avg"] = (t["sec"] / t["ok"]) if t["ok"] else 0.0
    return t


def month_summary() -> Dict[str, float]:
    return summary(date.today().day)


def by_model(days: int = 30) -> Dict[str, List[dict]]:
    """{group: [ {id, n, fail, tokens, avg}, ... ] sorted by requests}."""
    data = _load()
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    acc: Dict[str, dict] = {}
    for d, models in data.items():
        if d < start:
            continue
        for mid, r in models.items():
            a = acc.setdefault(mid, {"id": mid, "g": r.get("g") or group_of(mid), "n": 0, "ok": 0, "fail": 0, "tokens": 0, "sec": 0.0})
            a["n"] += r.get("n", 0); a["ok"] += r.get("ok", 0); a["fail"] += r.get("fail", 0)
            a["tokens"] += r.get("tin", 0) + r.get("tout", 0); a["sec"] += r.get("sec", 0.0)
    out: Dict[str, List[dict]] = {g: [] for g in GROUPS}
    for a in acc.values():
        a["avg"] = a["sec"] / a["ok"] if a["ok"] else 0.0
        out.setdefault(a["g"], []).append(a)
    for g in out:
        out[g].sort(key=lambda x: -x["n"])
    return out


def per_day(days: int = 14) -> List[tuple]:
    data = _load()
    res = []
    for i in range(days - 1, -1, -1):
        d = (date.today() - timedelta(days=i)).isoformat()
        res.append((d, int(sum(r.get("n", 0) for r in data.get(d, {}).values()))))
    return res
