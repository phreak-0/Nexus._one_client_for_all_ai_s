"""Tiny timing log: writes nexus_timing.log next to main.py so a slow reply can be diagnosed exactly.
Each line is '+seconds since the message was sent  event  detail'. Prompts are cut to 60 characters; no keys are logged."""
import threading
import time
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / "nexus_timing.log"
_T0 = [time.perf_counter()]
_LOCK = threading.Lock()
_SEEN_DELTA = [False]


def _write(line: str) -> None:
    try:
        with _LOCK:
            if LOG.exists() and LOG.stat().st_size > 300_000:
                LOG.write_text("", encoding="utf-8")
            with open(LOG, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass


def start_turn(label: str) -> None:
    _T0[0] = time.perf_counter()
    _SEEN_DELTA[0] = False
    _write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')}  {label[:60]!r}")


def mark(event: str, detail: str = "") -> None:
    _write(f"+{time.perf_counter() - _T0[0]:8.3f}s  {event:<22} {str(detail)[:220]}")


def first_delta(detail: str = "") -> None:
    if not _SEEN_DELTA[0]:
        _SEEN_DELTA[0] = True
        mark("first text", detail)
