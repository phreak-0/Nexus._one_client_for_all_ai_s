"""Puter bridge: ChatGPT / Claude / Gemini models through the user's own (free) Puter account, no API key and no CLI.

How it works: puter.js only runs inside a browser engine, so Nexus keeps one hidden QtWebEngine page on a tiny local
http server (http://127.0.0.1:8766/ - Puter signs you in by the page's origin, so the port is fixed). The page loads
https://js.puter.com/v2/ and exposes window.nx. Python talks to it with runJavaScript and polls a JSON event buffer;
nothing is scraped and no password ever touches Nexus: Puter's own sign-in window opens inside a Nexus dialog.
"""
from __future__ import annotations

import itertools
import json
import os
import queue
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional

from app.auth import load_setting_value, save_setting_value

PORT = 8766
_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Nexus Puter</title>
<script src="https://js.puter.com/v2/"></script></head><body style="font:14px system-ui;padding:16px">Nexus Puter bridge
<script>
window.nx={buf:[],stop:{},
 push(o){this.buf.push(o)},
 drain(){const b=this.buf;this.buf=[];return JSON.stringify(b)},
 txt(x){if(x==null)return"";if(typeof x==="string")return x;if(Array.isArray(x))return x.map(i=>nx.txt(i)).join("");
  if(x.text!=null)return String(x.text);if(x.message)return nx.txt(x.message.content!=null?x.message.content:x.message);if(x.content!=null)return nx.txt(x.content);return""},
 async status(){try{if(window.puter&&puter.auth&&await puter.auth.isSignedIn()){const u=await puter.auth.getUser();this.push({t:"status",user:(u&&u.username)||"signed in"})}else this.push({t:"status",user:""})}catch(e){this.push({t:"status",user:"",err:String(e)})}},
 async models(){try{const l=await puter.ai.listModels();this.push({t:"models",list:(Array.isArray(l)?l:[]).map(m=>typeof m==="string"?m:(m.id||m.name||"")).filter(Boolean)})}catch(e){this.push({t:"models",list:[],err:String(e)})}},
 async signin(){try{await puter.auth.signIn()}catch(e){this.push({t:"note",msg:String(e)})}await this.status();await this.models()},
 async signout(){try{await puter.auth.signOut()}catch(e){}await this.status()},
 cancel(rid){this.stop[rid]=1},
 async chat(rid,model,msgs,img){
  try{let res;const opts={model:model,stream:true};
   if(img){const tr=msgs.map(m=>(m.role==="user"?"User: ":"Assistant: ")+m.content).join("\\n");res=await puter.ai.chat(tr,img,opts)}
   else{try{res=await puter.ai.chat(msgs,opts)}catch(e){if(!/messag|array|string|invalid|type|prompt/i.test(String(e&&e.message||e)))throw e;res=await puter.ai.chat(msgs.map(m=>(m.role==="user"?"User: ":"Assistant: ")+m.content).join("\\n\\n"),opts)}}
   let acc="";
   if(res&&typeof res[Symbol.asyncIterator]==="function"){for await(const p of res){if(this.stop[rid])break;const t=nx.txt(p);if(t){acc+=t;this.push({t:"delta",rid:rid,text:acc})}}}
   else{acc=nx.txt(res);this.push({t:"delta",rid:rid,text:acc})}
   this.push({t:"done",rid:rid,text:acc})}
  catch(e){this.push({t:"error",rid:rid,msg:(e&&(e.message||e.error||JSON.stringify(e)))||String(e)})}}
};
nx.status();nx.models();
</script></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:  # noqa: D401
        pass

    def do_GET(self) -> None:
        body = _PAGE.encode("utf-8")
        self.send_response(200 if self.path.split("?")[0] in ("/", "/index.html") else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


_FAMILIES = (
    ("claude", re.compile(r"claude|anthropic", re.I)),
    ("chatgpt", re.compile(r"gpt|openai|(^|[/:-])o\d", re.I)),
    ("gemini", re.compile(r"gemini|google", re.I)),
)
_SKIP = re.compile(r"embed|image|tts|whisper|audio|moderation|dall|imagen|veo|video|realtime|transcribe", re.I)


def family_of(model_id: str) -> str:
    if _SKIP.search(model_id):
        return ""
    for prov, rx in _FAMILIES:
        if rx.search(model_id):
            return prov
    return ""


def signed_in_user() -> str:
    return load_setting_value("puter_user", "") or ""


def cached_models() -> List[str]:
    try:
        return [str(x) for x in json.loads(load_setting_value("puter_models", "[]") or "[]")]
    except Exception:
        return []


class PuterError(RuntimeError):
    pass


_BRIDGE: "Optional[PuterBridge]" = None


def get_bridge() -> "Optional[PuterBridge]":
    return _BRIDGE


def init_bridge(parent=None) -> "Optional[PuterBridge]":
    """Call once from the GUI thread after QApplication exists. Returns None when QtWebEngine is unavailable."""
    global _BRIDGE
    if _BRIDGE is not None:
        return _BRIDGE
    try:
        _BRIDGE = PuterBridge(parent)
    except Exception as exc:  # QtWebEngine missing / failed to start
        _BRIDGE = None
        save_setting_value("puter_error", str(exc)[:200])
    return _BRIDGE


def cancel_all() -> None:
    b = _BRIDGE
    if b is not None:
        b.cancel_all()


try:
    from PySide6.QtCore import QObject, QStandardPaths, QTimer, QUrl, Signal, Slot
except Exception:  # pragma: no cover - lets the module import without Qt for tests
    QObject = object  # type: ignore[assignment,misc]

    def Signal(*a, **k):  # type: ignore[no-redef]
        return None

    def Slot(*a, **k):  # type: ignore[no-redef]
        return lambda f: f


class PuterBridge(QObject):  # type: ignore[misc]
    _exec = Signal(str)       # worker thread -> GUI thread: run this JavaScript
    changed = Signal()        # status / model list changed

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWidgets import QDialog, QVBoxLayout

        self._ids = itertools.count(1)
        self._queues: Dict[int, "queue.Queue[dict]"] = {}
        self._popups: list = []
        self.loaded = False
        self.last_note = ""

        self._port = PORT
        self._server: Optional[ThreadingHTTPServer] = None
        for p in range(PORT, PORT + 10):
            try:
                self._server = ThreadingHTTPServer(("127.0.0.1", p), _Handler)
                self._port = p
                break
            except OSError:
                continue
        if self._server is None:
            raise PuterError("No free local port for the Puter bridge")
        threading.Thread(target=self._server.serve_forever, daemon=True, name="puter-http").start()

        store = Path(os.path.expanduser("~")) / ".nexus_m3" / "puter_profile"
        store.mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile("nexus_puter", self)
        self.profile.setPersistentStoragePath(str(store))
        self.profile.setCachePath(str(store / "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)

        bridge = self

        class _Page(QWebEnginePage):
            def createWindow(self, _type):  # Puter's sign-in opens a popup: show it in a Nexus dialog
                dlg = QDialog()
                dlg.setWindowTitle("Puter sign in")
                dlg.resize(520, 680)
                lay = QVBoxLayout(dlg)
                lay.setContentsMargins(0, 0, 0, 0)
                view = QWebEngineView(dlg)
                page = _Page(bridge.profile, view)
                view.setPage(page)
                lay.addWidget(view)
                page.windowCloseRequested.connect(dlg.close)
                dlg.finished.connect(lambda _=0, d=dlg: bridge._popups.remove(d) if d in bridge._popups else None)
                bridge._popups.append(dlg)
                dlg.show()
                return page

        self.page = _Page(self.profile, self)
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        self.page.loadFinished.connect(self._on_loaded)
        self._exec.connect(self._run_js)
        self.view = QWebEngineView()           # never shown; keeps the page alive
        self.view.setPage(self.page)
        self.page.load(QUrl(f"http://127.0.0.1:{self._port}/"))

        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self._tick = 0

    # ---------------- GUI thread ----------------
    def _on_loaded(self, ok: bool) -> None:
        self.loaded = bool(ok)
        try:
            from PySide6.QtWebEngineCore import QWebEnginePage

            self.page.setLifecycleState(QWebEnginePage.LifecycleState.Active)
        except Exception:
            pass

    @Slot(str)
    def _run_js(self, code: str) -> None:
        if self.loaded:
            self.page.runJavaScript(code)
        else:  # page still loading: retry shortly
            QTimer.singleShot(250, lambda c=code: self._run_js(c))

    def _poll(self) -> None:
        self._tick += 1
        if not self.loaded:
            return
        if not self._queues and self._tick % 15:   # idle: poll about every 0.6 s
            return
        self.page.runJavaScript("nx.drain()", self._on_events)

    def _on_events(self, raw) -> None:
        try:
            events = json.loads(raw) if raw else []
        except Exception:
            return
        touched = False
        for ev in events:
            t = ev.get("t")
            if t == "status":
                save_setting_value("puter_user", str(ev.get("user") or ""))
                touched = True
            elif t == "models":
                lst = [m for m in ev.get("list", []) if family_of(str(m))]
                if lst:
                    save_setting_value("puter_models", json.dumps(lst))
                touched = True
            elif t == "note":
                self.last_note = str(ev.get("msg") or "")
                touched = True
            else:
                q = self._queues.get(int(ev.get("rid", 0) or 0))
                if q is not None:
                    q.put(ev)
        if touched:
            self.changed.emit()

    # ---------------- callable from any thread ----------------
    def sign_in(self) -> None:
        self._exec.emit("nx.signin()")

    def sign_out(self) -> None:
        self._exec.emit("nx.signout()")

    def refresh(self) -> None:
        self._exec.emit("nx.status();nx.models();")

    def cancel_all(self) -> None:
        for rid in list(self._queues):
            self._exec.emit(f"nx.cancel({rid})")
            try:
                self._queues[rid].put({"t": "error", "rid": rid, "msg": "Cancelled"})
            except Exception:
                pass

    def chat(
        self,
        model: str,
        messages: List[Dict[str, str]],
        image_data_url: str = "",
        on_delta: Optional[Callable[[str], None]] = None,
        timeout: float = 120.0,
    ) -> str:
        rid = next(self._ids)
        q: "queue.Queue[dict]" = queue.Queue()
        self._queues[rid] = q
        clean = [{"role": m["role"], "content": str(m["content"])[:12000]} for m in messages if m.get("role") in ("user", "assistant")]
        self._exec.emit(f"nx.chat({rid},{json.dumps(model)},{json.dumps(clean)},{json.dumps(image_data_url or '')})")
        text = ""
        started = time.monotonic()
        got_first = False
        try:
            while True:
                limit = timeout if got_first else max(timeout, 180.0)  # first token may wait for the sign-in popup
                if time.monotonic() - started > limit:
                    self._exec.emit(f"nx.cancel({rid})")
                    raise PuterError("Puter timed out")
                try:
                    ev = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                t = ev.get("t")
                if t == "delta":
                    got_first = True
                    text = str(ev.get("text") or "")
                    if on_delta:
                        on_delta(text)
                elif t == "done":
                    return str(ev.get("text") or text)
                elif t == "error":
                    msg = str(ev.get("msg") or "Puter error")
                    if msg == "Cancelled":
                        from app.cli_session import CancelledError

                        raise CancelledError("Cancelled")
                    raise PuterError(msg[:300])
        finally:
            self._queues.pop(rid, None)
