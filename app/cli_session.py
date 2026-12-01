"""Persistent Claude CLI sessions: one long-running `claude -p` process per model, so replies skip the
2-4 s process start-up, stream word by word, can be cancelled, and images go straight to the model
(no slow file-reading tool loop)."""
import atexit
import base64
import json
import mimetypes
import os
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app import perf
from app.cli_auth import find_binary_path, strip_ansi

Msg = Dict[str, str]


class CancelledError(RuntimeError):
    pass


def _image_block(path: str) -> Optional[Dict[str, object]]:
    try:
        if os.path.getsize(path) > 12_000_000:
            return None
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as fh:
            data = base64.b64encode(fh.read()).decode("ascii")
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    except OSError:
        return None


def describe_tool(name: str, inp: Dict[str, object]) -> str:
    """Plain-language line for what the agent is doing, shown live while it works."""
    def short(v: object, n: int = 90) -> str:
        t = str(v or "").replace("\n", " ").strip()
        return t if len(t) <= n else t[: n - 1] + "…"
    base = lambda v: os.path.basename(str(v or "")) or str(v or "")  # noqa: E731
    n = (name or "tool").lower()
    if n in ("read", "view"):
        return f"Reading {base(inp.get('file_path') or inp.get('path'))}"
    if n == "grep":
        return f"Searching files for “{short(inp.get('pattern'), 50)}”"
    if n in ("glob", "ls", "list"):
        return f"Looking through files ({short(inp.get('pattern') or inp.get('path'), 50)})"
    if n == "bash":
        return f"Running: {short(inp.get('command'))}"
    if n == "websearch":
        return f"Searching the web: {short(inp.get('query'), 70)}"
    if n == "webfetch":
        return f"Reading {short(inp.get('url'), 70)}"
    if n in ("edit", "write", "multiedit", "notebookedit"):
        return f"Editing {base(inp.get('file_path') or inp.get('notebook_path'))}"
    if n in ("task", "agent"):
        return f"Delegating: {short(inp.get('description'), 70)}"
    return f"Using {name}"


def agent_tools() -> Tuple[str, str]:
    """(tools list, mode) from Settings. 'readonly' = read files + web; 'full' adds commands and edits; 'off' = chat only."""
    from app.cli_auth import agent_mode
    mode = agent_mode()
    if mode == "off":
        return "", mode
    tools = "Read,Grep,Glob,WebSearch,WebFetch"
    if mode == "full":
        tools += ",Bash,Edit,Write"
    return tools, mode


def agent_workdir() -> str:
    try:
        from app.auth import load_setting_value
        d = load_setting_value("agent_workdir", "") or ""
    except Exception:
        d = ""
    if d and os.path.isdir(d):
        return d
    w = Path(tempfile.gettempdir()) / "nexus_cli_cwd"
    w.mkdir(parents=True, exist_ok=True)
    return str(w)


class ClaudeSession:
    def __init__(self, model: str = "") -> None:
        self.model = model
        self.proc: Optional[subprocess.Popen] = None  # type: ignore[type-arg]
        self.lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self.lock = threading.RLock()
        self.seen: List[Tuple[str, str]] = []
        self.system_sig = ""
        self.stderr_tail = ""
        self.cancelled = False
        self._announced: set = set()
        self.extra_flags = True  # --strict-mcp-config / --tools "" ; dropped automatically if this CLI version rejects them

    # ---- process management -------------------------------------------------
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _spawn(self) -> None:
        self.kill()
        args = self._build_args()
        workdir = Path(agent_workdir())
        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        self.lines = queue.Queue()
        self.stderr_tail = ""
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1, cwd=str(workdir), env=env,
        )
        proc = self.proc
        q = self.lines

        def _out() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    q.put(line)
            finally:
                q.put(None)

        def _err() -> None:
            try:
                assert proc.stderr is not None
                for line in proc.stderr:
                    self.stderr_tail = (self.stderr_tail + line)[-1500:]
            except Exception:
                pass

        threading.Thread(target=_out, daemon=True).start()
        threading.Thread(target=_err, daemon=True).start()
        self.seen = []

    NAME = "Claude CLI"

    def _build_args(self) -> List[str]:
        bin_path = find_binary_path("claude")
        if not bin_path:
            raise RuntimeError("Claude CLI is not installed.")
        args = [bin_path, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages", "--no-session-persistence"]
        tools, _mode = agent_tools()
        if self.extra_flags:
            args += ["--strict-mcp-config", "--tools", tools]
        if tools:
            args += ["--allowedTools", tools]
        if self.model:
            args += ["--model", self.model]
        return args

    def _activity(self, ev: Dict[str, object]) -> List[str]:
        out: List[str] = []
        kind = ev.get("type")
        if kind == "stream_event":
            e = ev.get("event") or {}
            cb = e.get("content_block") or {}  # type: ignore[union-attr]
            if e.get("type") == "content_block_start" and cb.get("type") in ("thinking", "redacted_thinking"):  # type: ignore[union-attr]
                if "think" not in self._announced:
                    self._announced.add("think")
                    out.append("Thinking…")
        elif kind == "assistant":
            for b in ((ev.get("message") or {}).get("content") or []):  # type: ignore[union-attr]
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") not in self._announced:
                    self._announced.add(str(b.get("id")))
                    out.append(describe_tool(str(b.get("name")), b.get("input") or {}))  # type: ignore[arg-type]
                    self._announced.discard("think")
        return out

    def _make_line(self, text: str, images: List[str]) -> str:
        content: List[Dict[str, object]] = [b for b in (_image_block(p) for p in images) if b]
        content.append({"type": "text", "text": text})
        return json.dumps({"type": "user", "message": {"role": "user", "content": content}})

    def _handle(self, ev: Dict[str, object], buf: str) -> Tuple[str, Optional[Tuple[str, int]]]:
        """Returns (new_buffer, (final_text, tokens) once the turn is complete)."""
        kind = ev.get("type")
        if kind == "stream_event":
            e = ev.get("event") or {}
            d = e.get("delta") or {}  # type: ignore[union-attr]
            if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":  # type: ignore[union-attr]
                buf += str(d.get("text", ""))
        elif kind == "result":
            text = str(ev.get("result") or buf).strip()
            if ev.get("is_error"):
                raise RuntimeError(text[:300] or "Claude CLI returned an error.")
            usage = ev.get("usage") or {}
            tokens = int(usage.get("input_tokens", 0) or 0) + int(usage.get("output_tokens", 0) or 0)  # type: ignore[union-attr]
            return buf, (text, tokens)
        return buf, None

    def kill(self) -> None:
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def cancel(self) -> None:
        self.cancelled = True
        self.kill()  # next request starts a fresh process

    def prewarm(self) -> None:
        with self.lock:
            if not self.alive():
                self._spawn()

    # ---- asking -------------------------------------------------------------
    def ask(
        self,
        system: str,
        messages: List[Msg],
        images: List[str],
        model_id: str,
        on_delta: Optional[Callable[[str], None]] = None,
        timeout: float = 150.0,
        on_activity: Optional[Callable[[str], None]] = None,
    ) -> Tuple[str, int]:
        with self.lock:
            self.cancelled = False
            sig = str(hash((system, agent_tools(), agent_workdir())))
            self._announced = set()
            prior = [(m["role"], m["content"]) for m in messages[:-1]]
            fresh = (not self.alive()) or sig != self.system_sig or self.seen != prior[: len(self.seen)]
            perf.mark("session.ask", f"{self.NAME} model={self.model or 'default'} fresh={fresh}")
            if fresh:
                self._spawn()
                perf.mark("process spawned", f"pid={self.proc.pid if self.proc else '?'} args={' '.join(a for a in self.proc.args[:-0 or None] if a.startswith('-'))[:160] if self.proc else ''}")
                self.system_sig = sig
            delta = prior if fresh else prior[len(self.seen):]

            parts: List[str] = []
            if fresh and system.strip():
                parts.append(f"[Instructions]\n{system.strip()[:3000]}")
            if delta:
                convo = "\n\n".join(f"{'User' if r == 'user' else 'Assistant'}: {c[:3000]}" for r, c in delta[-8:])
                parts.append(f"[Conversation so far]\n{convo}")
            parts.append(messages[-1]["content"])
            line = self._make_line("\n\n".join(parts), images)

            assert self.proc is not None and self.proc.stdin is not None
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
                perf.mark("prompt sent to CLI", f"{len(line)} bytes")
            except OSError as exc:
                self.kill()
                raise RuntimeError(f"{self.NAME} session closed: {exc}") from exc

            buf = ""
            deadline = time.monotonic() + timeout
            while True:
                if self.cancelled:
                    raise CancelledError("Cancelled")
                try:
                    raw = self.lines.get(timeout=0.25)
                except queue.Empty:
                    if time.monotonic() > deadline:
                        self.kill()
                        raise RuntimeError(f"{self.NAME} timed out after {int(timeout)}s.")
                    continue
                if raw is None:
                    if self.cancelled:
                        raise CancelledError("Cancelled")
                    err = strip_ansi(self.stderr_tail).strip()
                    perf.mark("cli process ended", f"stderr={err[:300]!r}")
                    if self.extra_flags and ("unknown option" in err.lower() or "unknown argument" in err.lower()):
                        self.extra_flags = False  # older CLI: retry once without the optional flags
                        self.kill()
                        return self.ask(system, messages, images, model_id, on_delta, timeout, on_activity)
                    self.kill()
                    raise RuntimeError(err[:300] or f"{self.NAME} exited unexpectedly (is it signed in? run Sign in in Settings).")
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                _k = str(ev.get("type") or ev.get("event"))
                _sub = str((ev.get("event") or {}).get("type") if isinstance(ev.get("event"), dict) else (ev.get("step_update") or {}).get("step_type", "")) if _k else ""
                if _sub not in ("content_block_delta", "agent_response") and _k != "ping":
                    perf.mark("cli event", (f"{_k} {_sub} " + json.dumps(ev, ensure_ascii=False)[:260]).strip())
                if on_activity:
                    for line_txt in self._activity(ev):
                        on_activity(line_txt)
                before = buf
                try:
                    buf, done = self._handle(ev, buf)
                except RuntimeError:
                    self.kill()
                    raise
                if buf != before and on_delta:
                    perf.first_delta()
                    on_delta(buf)
                if done is not None:
                    text, tokens = done
                    self.seen = prior + [("user", messages[-1]["content"]),
                                         ("assistant", f"[Previous answer by {model_id}]:\n{text}")]
                    return text, tokens or max(1, (len(text) + len(line)) // 4)


class AgySession(ClaudeSession):
    """Persistent Antigravity CLI (`agy -p --input-format stream-json`): one process, many turns, so no
    per-message start-up cost. Text only (agy's stream input accepts text blocks only)."""
    NAME = "Antigravity CLI"

    def _build_args(self) -> List[str]:
        bin_path = find_binary_path("agy")
        if not bin_path:
            raise RuntimeError("Antigravity CLI (agy) is not installed.")
        # NOTE: for agy, `-p` takes the prompt as its value, so streaming input is used WITHOUT -p (per agy docs).
        args = [bin_path, "--input-format", "stream-json", "--output-format", "stream-json"]
        if agent_tools()[1] == "full":
            args.append("--dangerously-skip-permissions")
        if self.model:
            args += ["--model", self.model]
        return args

    def _activity(self, ev: Dict[str, object]) -> List[str]:
        if ev.get("event") != "step_update":
            return []
        su = ev.get("step_update") or ev
        st = str(su.get("step_type") or "")  # type: ignore[union-attr]
        idx = str(su.get("step_index"))  # type: ignore[union-attr]
        if not st or st == "agent_response" or idx in self._announced:
            return []
        self._announced.add(idx)
        detail = ""
        for k in ("command", "path", "file", "query", "url", "tool_name", "title", "description"):
            v = su.get(k)  # type: ignore[union-attr]
            if v:
                detail = str(v).replace("\n", " ")[:90]
                break
        label = st.replace("_", " ").strip().capitalize()
        return [f"{label}: {detail}" if detail else label]

    def _make_line(self, text: str, images: List[str]) -> str:
        return json.dumps({"event": "user", "message": {"content": [{"type": "text", "text": text}]}})

    def _handle(self, ev: Dict[str, object], buf: str) -> Tuple[str, Optional[Tuple[str, int]]]:
        kind = ev.get("event")
        if kind == "step_update":
            su = ev.get("step_update") or ev
            if su.get("step_type") == "agent_response" and su.get("text_delta"):  # type: ignore[union-attr]
                buf += str(su.get("text_delta"))  # type: ignore[union-attr]
        elif kind == "result":
            res = ev.get("result") or ev
            text = str(res.get("response") or buf).strip()  # type: ignore[union-attr]
            if str(res.get("status", "SUCCESS")).upper() not in ("SUCCESS", "OK", "DONE"):  # type: ignore[union-attr]
                raise RuntimeError(text[:300] or "Antigravity CLI returned an error.")
            usage = res.get("usage") or {}  # type: ignore[union-attr]
            tokens = 0
            if isinstance(usage, dict):
                tokens = sum(int(v) for v in usage.values() if isinstance(v, (int, float)))
            return buf, (text, tokens)
        return buf, None


_SESSIONS: Dict[str, ClaudeSession] = {}
_LOCK = threading.Lock()


def get_session(model: str = "", cli: str = "claude") -> ClaudeSession:
    key = f"{cli}:{model}"
    with _LOCK:
        if key not in _SESSIONS:
            _SESSIONS[key] = AgySession(model) if cli == "antigravity" else ClaudeSession(model)
        return _SESSIONS[key]


def prewarm_async(model: str = "haiku", cli: str = "claude") -> None:
    def _run() -> None:
        try:
            get_session(model, cli).prewarm()
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def cancel_all() -> None:
    with _LOCK:
        sessions = list(_SESSIONS.values())
    for s in sessions:
        s.cancel()


def shutdown() -> None:
    with _LOCK:
        sessions = list(_SESSIONS.values())
    for s in sessions:
        s.kill()


atexit.register(shutdown)
