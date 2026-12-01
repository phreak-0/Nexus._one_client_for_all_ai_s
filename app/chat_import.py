"""Import chat history from official data exports (no provider offers a history API).

ChatGPT : Settings > Data controls > Export data  -> zip / conversations.json
Claude  : Settings > Privacy > Export data        -> zip / conversations.json
"""
import json
import zipfile
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from app.models import ChatMessage

Imported = Tuple[str, str, float, List[ChatMessage]]  # title, provider, updated_at, messages


def _load_json_from(path: str) -> object:
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith("conversations.json")]
            if not names:
                raise ValueError("No conversations.json found inside the zip.")
            with zf.open(names[0]) as fh:
                return json.loads(fh.read().decode("utf-8"))
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _iso_to_ts(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return 0.0


def _chatgpt_text(msg: Dict[str, object]) -> str:
    content = msg.get("content") or {}
    parts = content.get("parts") if isinstance(content, dict) else None
    out: List[str] = []
    for p in parts or []:
        if isinstance(p, str):
            out.append(p)
        elif isinstance(p, dict) and isinstance(p.get("text"), str):
            out.append(p["text"])
    return "\n".join(x for x in out if x).strip()


def _parse_chatgpt(data: List[Dict[str, object]]) -> List[Imported]:
    results: List[Imported] = []
    for conv in data:
        mapping = conv.get("mapping")
        if not isinstance(mapping, dict):
            continue
        # walk from current_node back to the root so only the visible branch is kept
        chain: List[Dict[str, object]] = []
        node_id: Optional[str] = conv.get("current_node") if isinstance(conv.get("current_node"), str) else None
        seen = set()
        while node_id and node_id in mapping and node_id not in seen:
            seen.add(node_id)
            node = mapping[node_id]
            chain.append(node)
            node_id = node.get("parent")
        chain.reverse()
        msgs: List[ChatMessage] = []
        for node in chain:
            m = node.get("message")
            if not isinstance(m, dict):
                continue
            role = (m.get("author") or {}).get("role")
            if role not in ("user", "assistant"):
                continue
            text = _chatgpt_text(m)
            if not text:
                continue
            msgs.append(ChatMessage(
                role=role, content=text, timestamp=m.get("create_time"),
                provider="chatgpt" if role == "assistant" else None,
                model_id=(m.get("metadata") or {}).get("model_slug") if role == "assistant" else None,
            ))
        if msgs:
            results.append((str(conv.get("title") or "ChatGPT chat"), "chatgpt",
                            float(conv.get("update_time") or conv.get("create_time") or 0), msgs))
    return results


def _parse_claude(data: List[Dict[str, object]]) -> List[Imported]:
    results: List[Imported] = []
    for conv in data:
        raw = conv.get("chat_messages")
        if not isinstance(raw, list):
            continue
        msgs: List[ChatMessage] = []
        for m in raw:
            sender = m.get("sender")
            role = "user" if sender == "human" else ("assistant" if sender == "assistant" else "")
            if not role:
                continue
            text = m.get("text") if isinstance(m.get("text"), str) else ""
            if not text:
                parts = [c.get("text", "") for c in (m.get("content") or []) if isinstance(c, dict)]
                text = "\n".join(p for p in parts if p)
            text = text.strip()
            if not text:
                continue
            msgs.append(ChatMessage(
                role=role, content=text, timestamp=_iso_to_ts(m.get("created_at")) or None,
                provider="claude" if role == "assistant" else None,
            ))
        if msgs:
            results.append((str(conv.get("name") or "Claude chat"), "claude",
                            _iso_to_ts(conv.get("updated_at")) or _iso_to_ts(conv.get("created_at")), msgs))
    return results


def import_export_file(path: str) -> List[Imported]:
    data = _load_json_from(path)
    if not isinstance(data, list):
        raise ValueError("Unrecognised export format (expected a list of conversations).")
    if data and isinstance(data[0], dict) and "mapping" in data[0]:
        return _parse_chatgpt(data)
    if data and isinstance(data[0], dict) and "chat_messages" in data[0]:
        return _parse_claude(data)
    raise ValueError("Unrecognised export: only ChatGPT and Claude exports (conversations.json) are supported.")
