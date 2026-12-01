import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from app import perf
from app.auth import load_setting_value, save_provider_auth_session, save_setting_value
from app.models import ProviderId

CLI_PREFIX_DIR = Path.home() / ".nexus_cli"

CLI_SPECS: Dict[str, Dict[str, object]] = {
    "claude": {
        "provider": "claude",
        "binary": "claude",
        "package_name": "@anthropic-ai/claude-code",
        "install_command": "npm install -g @anthropic-ai/claude-code",
        "login_command": "claude auth login",
        "cred_files": [
            Path.home() / ".claude" / ".credentials.json",
            Path.home() / ".claude.json",
        ],
        "npm_installable": True,
    },
    "antigravity": {
        "provider": "gemini",
        "display": "Google Antigravity CLI",
        "binary": "agy",
        "package_name": "antigravity-cli",
        "install_command": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
        "install_command_windows": "irm https://antigravity.google/cli/install.ps1 | iex",
        "login_command": "agy",
        "cred_files": [],
        "npm_installable": False,
        "script_installable": True,
    },
    "chatgpt": {
        "provider": "chatgpt",
        "binary": "codex",
        "package_name": "@openai/codex",
        "install_command": "npm install -g @openai/codex",
        "login_command": "codex login",
        "cred_files": [
            Path.home() / ".codex" / "auth.json",
            Path.home() / ".codex" / "config.toml",
        ],
        "npm_installable": True,
    },
}


# Gemini / AI Studio via CLI is served ONLY by Antigravity CLI (Google ended the old Gemini CLI for personal accounts).
for _alias in ("gemini", "ai_studio"):
    CLI_SPECS[_alias] = {**CLI_SPECS["antigravity"], "provider": _alias}

LOGIN_ARGV: Dict[str, List[str]] = {
    "claude": ["claude", "auth", "login"],
    "chatgpt": ["codex", "login"],
    "antigravity": ["agy"],
    "gemini": ["agy"],
    "ai_studio": ["agy"],
}


def launch_cli_login(provider: str) -> Tuple[bool, str]:
    """Opens a terminal window running the official CLI's own sign-in (browser: Google / email / account)."""
    argv = LOGIN_ARGV.get(provider)
    if not argv:
        return False, f"{provider} has no account sign-in CLI. Use the Web Chats page or an API key."
    bin_path = find_binary_path(argv[0])
    if not bin_path:
        return False, f"{argv[0]} is not installed yet - press Install CLI first."
    cmd = [bin_path] + argv[1:]
    try:
        if os.name == "nt":
            subprocess.Popen(["cmd", "/c", "start", "Nexus sign-in", "cmd", "/k"] + cmd)
            return True, "Sign-in window opened. Finish the sign-in, then press Verify."
        quoted = " ".join(shlex.quote(c) for c in cmd)
        inner = f'{quoted}; echo; echo "Sign-in finished - you can close this window and press Verify in Nexus."; read -r -p "Press Enter to close" _'
        wrapped = ["bash", "-lc", inner]
        term_env = os.environ.get("TERMINAL", "")
        candidates = [term_env] if term_env else []
        candidates += ["kitty", "alacritty", "konsole", "gnome-terminal", "foot", "wezterm",
                       "xfce4-terminal", "tilix", "xterm", "x-terminal-emulator"]
        for term in candidates:
            path = shutil.which(term)
            if not path:
                continue
            name = os.path.basename(path)
            if name in ("kitty", "foot"):
                args = [path] + wrapped
            elif name == "gnome-terminal":
                args = [path, "--"] + wrapped
            elif name == "wezterm":
                args = [path, "start", "--"] + wrapped
            else:
                args = [path, "-e"] + wrapped
            subprocess.Popen(args, start_new_session=True)
            return True, "Sign-in window opened. Finish the sign-in, then press Verify."
        return False, "No terminal found. Open a terminal and run: " + " ".join(argv)
    except Exception as exc:
        return False, f"Could not open the sign-in window: {exc}"


def verify_cli_login(provider: str) -> Tuple[bool, str]:
    """Sends one tiny prompt through the CLI; success means the account sign-in really works."""
    try:
        text, _ = run_cli_prompt(provider, "Reply with exactly the word OK.", timeout=90.0, exact=True)  # type: ignore[arg-type]
    except Exception as exc:
        save_setting_value(f"cli_linked_{provider}", "")
        invalidate_cli_cache()
        first = str(exc).strip().splitlines()[0][:220] if str(exc).strip() else "failed"
        return False, f"Not signed in yet: {first}"
    save_setting_value(f"cli_linked_{provider}", "1")
    if provider in ("antigravity", "gemini", "ai_studio"):
        for k in ("antigravity", "gemini", "ai_studio"):
            save_setting_value(f"cli_linked_{k}", "1")
        save_setting_value("signed_in_gemini", "1")
        save_setting_value("signed_in_ai_studio", "1")
    invalidate_cli_cache()
    return True, "Signed in - this CLI now works with your account (no API key needed)."


def _looks_executable(path: Path) -> bool:
    """Skips broken npm stubs (e.g. an unfinished native-binary install that gives 'Exec format error')."""
    try:
        if not os.access(path, os.X_OK) and os.name != "nt":
            return False
        with open(path, "rb") as fh:
            head = fh.read(4)
        return head[:2] == b"#!" or head[:4] == b"\x7fELF" or head[:2] in (b"MZ", b"\xcf\xfa", b"\xca\xfe") or os.name == "nt"
    except OSError:
        return False


def find_binary_path(binary_name: str) -> Optional[str]:
    if not binary_name or "/" in binary_name or "\\" in binary_name:
        return None
    bin_dir = CLI_PREFIX_DIR / "node_modules" / ".bin"
    candidates = [bin_dir / binary_name]
    if os.name == "nt":
        candidates.insert(0, bin_dir / f"{binary_name}.cmd")
        candidates.insert(1, bin_dir / f"{binary_name}.exe")
    for cand in candidates:
        if cand.exists() and _looks_executable(cand):
            return str(cand)
    found = shutil.which(binary_name)
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / (binary_name + (".exe" if os.name == "nt" else ""))
    return str(local_bin) if local_bin.exists() else None


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
_VERSION_CACHE: Dict[str, str] = {}
_VERSION_LOCK = threading.Lock()
_STATUS_CACHE: Dict[str, Tuple[float, Dict[str, object]]] = {}
_STATUS_TTL = 20.0


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _probe_version(bin_path: str) -> str:
    try:
        res = subprocess.run(
            [bin_path, "--version"], shell=False, capture_output=True, text=True,
            timeout=6, check=False, stdin=subprocess.DEVNULL,
        )
        lines = strip_ansi(res.stdout or res.stderr or "").strip().splitlines()
        return lines[0][:48] if lines else "installed"
    except Exception:
        return "installed"


def _ensure_version_async(bin_path: str) -> None:
    with _VERSION_LOCK:
        if bin_path in _VERSION_CACHE:
            return
        _VERSION_CACHE[bin_path] = "installed"

    def _run() -> None:
        v = _probe_version(bin_path)
        with _VERSION_LOCK:
            _VERSION_CACHE[bin_path] = v
        _STATUS_CACHE.clear()

    threading.Thread(target=_run, daemon=True).start()


def invalidate_cli_cache() -> None:
    _STATUS_CACHE.clear()


def _cred_valid(provider: str, path: Path) -> bool:
    """A credentials file only counts when it really holds a login (config files alone do not mean 'signed in')."""
    try:
        if not path.is_file() or path.stat().st_size < 2:
            return False
        name = path.name
        if provider in ("chatgpt", "codex") or path.parent.name == ".codex":
            if name != "auth.json":
                return False  # ~/.codex/config.toml exists without any login
            data = json.loads(path.read_text(encoding="utf-8"))
            tokens = data.get("tokens") if isinstance(data, dict) else None
            return bool(
                (isinstance(tokens, dict) and (tokens.get("access_token") or tokens.get("refresh_token")))
                or (isinstance(data, dict) and data.get("OPENAI_API_KEY"))
            )
        if provider == "claude":
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return False
            if name == ".credentials.json":
                oauth = data.get("claudeAiOauth")
                return bool(isinstance(oauth, dict) and (oauth.get("accessToken") or oauth.get("refreshToken")))
            if name == ".claude.json":
                return bool(data.get("oauthAccount"))  # present only after `claude auth login`
        return True
    except Exception:
        return False


def inspect_cli_status(provider: str, fresh: bool = False) -> Dict[str, object]:
    """Fast status check: file-system only. Version probing runs once in a background thread."""
    spec = CLI_SPECS.get(provider)
    if not spec:
        raise ValueError(f"Unsupported CLI provider: {provider}")
    now = time.monotonic()
    cached = _STATUS_CACHE.get(provider)
    if cached and not fresh and now - cached[0] < _STATUS_TTL:
        return dict(cached[1])

    binary = str(spec["binary"])
    bin_path = find_binary_path(binary)
    installed = bool(bin_path)
    version = ""
    if bin_path:
        _ensure_version_async(bin_path)
        version = _VERSION_CACHE.get(bin_path, "installed")

    authenticated = False
    auth_source = ""
    for cred_path in spec["cred_files"]:  # type: ignore[attr-defined]
        if isinstance(cred_path, Path) and _cred_valid(provider, cred_path):
            authenticated = True
            auth_source = cred_path.name
            break

    # Claude / Codex keep their login in files we can read, so a stale "linked" flag must not make them look signed in.
    # (macOS Claude uses the keychain, and Antigravity has no readable file: those rely on the Verify test.)
    flag_counts = not spec["cred_files"] or (provider == "claude" and sys.platform == "darwin")
    if not authenticated and flag_counts and load_setting_value(f"cli_linked_{provider}", "") == "1":
        authenticated = True
        auth_source = "cli-session"
    if provider in ("gemini", "ai_studio") and load_setting_value("cli_dead_gemini", "") == "1":
        authenticated = False  # Google shut down personal-account Gemini CLI sign-in
        auth_source = "discontinued"

    result = {
        "provider": provider,
        "binary": binary,
        "package_name": str(spec["package_name"]),
        "installed": installed,
        "version": version,
        "authenticated": authenticated,
        "auth_source": auth_source,
        "install_command": str(spec["install_command"]),
        "login_command": str(spec["login_command"]),
        "npm_installable": bool(spec["npm_installable"]),
        "display": str(spec.get("display") or ""),
    }
    _STATUS_CACHE[provider] = (now, result)
    return dict(result)


def inspect_all_cli_statuses() -> Dict[str, Dict[str, object]]:
    return {pid: inspect_cli_status(pid) for pid in CLI_SPECS.keys()}


def install_provider_cli(provider: str) -> Tuple[bool, str, Dict[str, object]]:
    spec = CLI_SPECS.get(provider)
    if not spec:
        return False, f"Unsupported provider: {provider}", {}

    if spec.get("script_installable"):
        try:
            if os.name == "nt":
                cmd = ["powershell", "-NoProfile", "-Command", str(spec["install_command_windows"])]
            else:
                cmd = ["bash", "-c", str(spec["install_command"])]
            res = subprocess.run(cmd, shell=False, capture_output=True, text=True, timeout=240,
                                 check=False, stdin=subprocess.DEVNULL)
            invalidate_cli_cache()
            status = inspect_cli_status(provider, fresh=True)
            if status.get("installed"):
                return True, "Installed Antigravity CLI (agy). Run 'agy' once in a terminal to sign in.", status
            return False, strip_ansi(res.stderr or res.stdout or "Installer failed.")[:320], status
        except Exception as exc:
            return False, f"Antigravity CLI install failed: {exc}", inspect_cli_status(provider)

    if not bool(spec["npm_installable"]):
        ollama_bin = find_binary_path("ollama")
        if not ollama_bin:
            return (
                False,
                "Ollama is not installed yet. Install Ollama in the Local AI tab first, then run 'ollama pull deepseek-r1:7b'.",
                inspect_cli_status(provider),
            )
        try:
            res = subprocess.run(
                [ollama_bin, "pull", "deepseek-r1:7b"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if res.returncode != 0:
                return (
                    False,
                    (res.stderr or res.stdout or "Failed to pull DeepSeek local model.")[:300],
                    inspect_cli_status(provider),
                )
            return True, "Pulled deepseek-r1:7b via Ollama CLI.", inspect_cli_status(provider)
        except Exception as exc:
            return False, f"DeepSeek CLI setup failed: {exc}", inspect_cli_status(provider)

    npm_bin = shutil.which("npm")
    if not npm_bin:
        return (
            False,
            f"npm was not found on PATH. Install Node.js first, or run manually:\n{spec['install_command']}",
            inspect_cli_status(provider),
        )

    CLI_PREFIX_DIR.mkdir(parents=True, exist_ok=True)
    package_name = str(spec["package_name"])
    try:
        res = subprocess.run(
            [npm_bin, "install", "--prefix", str(CLI_PREFIX_DIR), package_name, "--no-audit", "--no-fund"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        status = inspect_cli_status(provider)
        if res.returncode != 0 and not status.get("installed"):
            err = (res.stderr or res.stdout or "npm install failed").strip()
            return False, err[:320], status
        return True, f"Installed {package_name} into {CLI_PREFIX_DIR}.", status
    except Exception as exc:
        return False, f"CLI installation failed: {exc}", inspect_cli_status(provider)


def sync_cli_auth_session(provider: str, account_label: str = "") -> Tuple[bool, str, Dict[str, object]]:
    if provider not in CLI_SPECS:
        return False, f"Unsupported provider: {provider}", {}
    status = inspect_cli_status(provider, fresh=True)
    if not status.get("installed"):
        return False, f"{status.get('binary')} is not installed yet - press Install CLI first.", status
    if not status.get("authenticated"):
        return False, (
            f"Not signed in yet. Run `{status.get('login_command')}` in a terminal, finish the sign-in in your browser, "
            "then press Verify."
        ), status
    save_setting_value(f"cli_linked_{provider}", "1")
    clean_label = account_label.strip() or f"{provider}-cli@local"
    session = {
        "email": clean_label,
        "name": f"{provider.replace('_', ' ').title()} CLI",
        "provider": "cli",
        "ai_provider": provider,
    }
    save_provider_auth_session(provider, session, token="")
    if provider in ("gemini", "ai_studio"):
        save_setting_value("signed_in_gemini", "1")
        save_setting_value("signed_in_ai_studio", "1")
    updated = inspect_cli_status(provider)
    return (
        True,
        f"CLI authentication linked ({updated.get('auth_source') or 'cli-session'}).",
        updated,
    )


def agent_mode() -> str:
    """'full' (default: same power as the CLI in your terminal), 'readonly', or 'off'. Settings -> Accounts, Keys & Agent."""
    m = os.environ.get("NEXUS_AGENT_TOOLS", "")
    if m not in ("off", "readonly", "full"):
        m = load_setting_value("agent_tools", "full") or "full"
    return m


def build_cli_args(provider: str, bin_path: str, prompt: str, model: str = "", images: Optional[List[str]] = None) -> List[str]:
    """Headless invocation per official CLI docs, with trust/approval prompts disabled."""
    if provider in ("gemini", "ai_studio"):
        args = [bin_path, "--skip-trust"]
        if model:
            args += ["-m", model]
        return args + ["-p", prompt]
    if provider == "antigravity":
        args = [bin_path, "-p", prompt, "--output-format", "text"]
        if agent_mode() == "full":
            args.append("--dangerously-skip-permissions")  # headless has no one to click "approve"; without this it waits, then fails
        if model:
            args += ["--model", model]
        return args
    if provider == "claude":
        args = [bin_path, "-p", prompt, "--output-format", "text", "--no-session-persistence"]
        for d in sorted({os.path.dirname(p) for p in (images or [])}):
            args += ["--add-dir", d]
        if model:
            args += ["--model", model]
        return args
    if provider == "chatgpt":
        args = [bin_path, "exec", "--skip-git-repo-check"]
        if agent_mode() == "full":
            args += ["--sandbox", "danger-full-access"]
        for p in images or []:
            args += ["-i", p]
        if model:
            args += ["-m", model]
        return args + [prompt]
    raise ValueError(f"Unsupported CLI provider: {provider}")


def _friendly_cli_error(provider: str, spec: Dict[str, object], err: str) -> str:
    low = err.lower()
    if "no longer supported" in low or "antigravity" in low:
        return ("Google ended Gemini CLI sign-in for personal accounts (June 2026). "
                "Use a Gemini API key from aistudio.google.com/apikey in Settings > Accounts instead.")
    if "trusted" in low and "directory" in low:
        return "Gemini CLI refused the working folder (trust check). Nexus now bypasses this automatically - update Gemini CLI if it persists."
    if any(k in low for k in ("not logged", "login", "authenticate", "unauthorized", "api key")):
        return f"{provider} CLI is not signed in. Open Settings > Accounts and press Sign in (or run '{spec['login_command']}' once)."
    if any(k in low for k in ("quota", "rate limit", "429", "exhausted", "usage limit")):
        return f"429 quota exhausted: {err[:200]}"
    return err[:320]


AGY_MODELS_FILE = Path.home() / ".nexus_m3" / "agy_models.json"
_AGY_REFRESHING = False
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{2,}$")
_SLUG_STOP = {"available", "models", "model", "name", "id", "slug", "default", "current", "usage", "error"}


def parse_model_listing(text: str) -> List[str]:
    out: List[str] = []
    for line in strip_ansi(text).splitlines():
        tokens = line.replace("*", " ").replace("•", " ").replace("-", " - ", 0).split()
        if not tokens:
            continue
        cand = tokens[0].strip(",:;|`")
        if cand.lower() in _SLUG_STOP or not _SLUG_RE.match(cand):
            continue
        if cand not in out:
            out.append(cand)
    return out[:25]


def cached_agy_models() -> List[str]:
    """Model slugs from `agy models` (cached on disk; refreshed in the background)."""
    global _AGY_REFRESHING
    models: List[str] = []
    stale = True
    try:
        data = json.loads(AGY_MODELS_FILE.read_text(encoding="utf-8"))
        models = [str(m) for m in data.get("models", [])]
        stale = time.time() - float(data.get("at", 0)) > 86_400
    except Exception:
        pass
    if stale and not _AGY_REFRESHING:
        bin_path = find_binary_path("agy")
        if bin_path:
            _AGY_REFRESHING = True

            def _run() -> None:
                global _AGY_REFRESHING
                try:
                    res = subprocess.run([bin_path, "models"], capture_output=True, text=True, timeout=25,
                                         stdin=subprocess.DEVNULL, check=False)
                    found = parse_model_listing(res.stdout or "")
                    if found:
                        AGY_MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
                        AGY_MODELS_FILE.write_text(json.dumps({"at": time.time(), "models": found}), encoding="utf-8")
                except Exception:
                    pass
                finally:
                    _AGY_REFRESHING = False

            threading.Thread(target=_run, daemon=True).start()
    return models


def pick_gemini_cli() -> str:
    return "antigravity"


def cli_ready_for(provider: str) -> bool:
    """True when any official CLI that can serve this provider is installed and signed in."""
    names = ["antigravity"] if provider in ("gemini", "ai_studio") else [provider]
    for n in names:
        try:
            st = inspect_cli_status(n)
        except Exception:
            continue
        if st.get("installed") and st.get("authenticated"):
            return True
    return False


_ACTIVE_PROCS: "set[subprocess.Popen]" = set()  # type: ignore[type-arg]
_CANCELLED_PIDS: "set[int]" = set()


def cancel_oneshots() -> None:
    """Stops every CLI call that is currently running (used by the Stop button)."""
    for proc in list(_ACTIVE_PROCS):
        _CANCELLED_PIDS.add(proc.pid)
        try:
            proc.kill()
        except Exception:
            pass


def run_cli_prompt(provider: ProviderId, prompt: str, timeout: float = 120.0, model: str = "", exact: bool = False, images: Optional[List[str]] = None) -> Tuple[str, int]:
    if provider in ("gemini", "ai_studio") and not exact:
        provider = pick_gemini_cli()  # type: ignore[assignment]
    spec = CLI_SPECS.get(provider)
    if not spec:
        raise ValueError(f"CLI fallback is unavailable for provider '{provider}'.")
    bin_path = find_binary_path(str(spec["binary"]))
    if not bin_path:
        raise ValueError(
            f"Official CLI '{spec['binary']}' is not installed. Install it in Settings -> CLI Tools & Auth."
        )

    if images and provider != "chatgpt":
        prompt = prompt + "\n\n[Attached image files - open and look at them to answer]\n" + "\n".join(images)
    args = build_cli_args(provider, bin_path, prompt, model, images)
    env = dict(os.environ)  # same environment as your terminal, so logins/keyrings behave identically
    env["NO_COLOR"] = "1"
    workdir = Path(tempfile.gettempdir()) / "nexus_cli_cwd"
    workdir.mkdir(parents=True, exist_ok=True)

    try:
        proc = subprocess.Popen(
            args, shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise RuntimeError(f"{spec['binary']} could not start ({exc}). Reinstall it from Settings > CLI Tools & Auth.") from exc
    _ACTIVE_PROCS.add(proc)
    perf.mark("one-shot CLI spawned", f"{provider} " + " ".join(a for a in args if a.startswith("-"))[:160])
    try:
        out_s, err_s = proc.communicate(timeout=timeout)
        perf.mark("one-shot CLI exited", f"code={proc.returncode} out={len(out_s or '')}B err={(err_s or '')[:120]!r}")
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise RuntimeError(f"{provider} CLI timed out after {int(timeout)}s.") from exc
    finally:
        _ACTIVE_PROCS.discard(proc)
    if proc.pid in _CANCELLED_PIDS:
        _CANCELLED_PIDS.discard(proc.pid)
        raise RuntimeError("Cancelled")
    res = subprocess.CompletedProcess(args, proc.returncode, out_s, err_s)
    output = strip_ansi(res.stdout or "").strip()
    err = strip_ansi(res.stderr or "").strip()
    combined = f"{err}\n{output}".lower()
    if provider == "antigravity" and "authentication required" in combined:
        save_setting_value("cli_linked_antigravity", "")
        invalidate_cli_cache()
        raise RuntimeError("Antigravity CLI is not signed in. Run 'agy' once in a terminal and sign in with Google.")
    if res.returncode != 0 and ("no longer supported" in combined or "antigravity" in combined):
        if provider in ("gemini", "ai_studio"):
            save_setting_value("cli_dead_gemini", "1")
            invalidate_cli_cache()
        raise RuntimeError(_friendly_cli_error(provider, spec, combined))
    if res.returncode != 0 or not output:
        raise RuntimeError(
            _friendly_cli_error(provider, spec, err or output)
            or f"CLI '{spec['binary']}' exited without output. Run '{spec['login_command']}' to authenticate."
        )
    est_tokens = max(1, (len(prompt) + len(output)) // 4)
    return output, est_tokens


def run_codex_stream(
    prompt: str,
    model: str = "",
    images: Optional[List[str]] = None,
    timeout: float = 180.0,
    on_activity: Optional[Callable[[str], None]] = None,
    on_delta: Optional[Callable[[str], None]] = None,
) -> Tuple[str, int]:
    """`codex exec --json`: streams what Codex is doing (reasoning, commands, searches, file changes)."""
    spec = CLI_SPECS["chatgpt"]
    bin_path = find_binary_path(str(spec["binary"]))
    if not bin_path:
        raise ValueError("ChatGPT CLI (Codex) is not installed. Install it in Settings -> CLI Tools & Auth.")
    args = [bin_path, "exec", "--json", "--skip-git-repo-check", "--sandbox", "danger-full-access" if agent_mode() == "full" else "read-only"]
    for p in images or []:
        args += ["-i", p]
    if model:
        args += ["-m", model]
    args.append(prompt)
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    workdir = Path(tempfile.gettempdir()) / "nexus_cli_cwd"
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", cwd=str(workdir), env=env, stdin=subprocess.DEVNULL, bufsize=1)
    except OSError as exc:
        raise RuntimeError(f"codex could not start ({exc}).") from exc
    _ACTIVE_PROCS.add(proc)
    perf.mark("codex spawned", " ".join(a for a in args if a.startswith("-"))[:160])
    err_buf: List[str] = []
    threading.Thread(target=lambda: err_buf.append(proc.stderr.read() if proc.stderr else ""), daemon=True).start()
    timer = threading.Timer(timeout, lambda: proc.poll() is None and proc.kill())
    timer.start()
    messages: List[str] = []
    tokens = 0
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            t = str(ev.get("type", ""))
            item = ev.get("item") or {}
            it = str(item.get("type", ""))
            perf.mark("codex event", f"{t} {it}".strip())
            if t == "item.started" and on_activity:
                if it == "command_execution":
                    on_activity("Running: " + str(item.get("command", ""))[:90].replace("\n", " "))
                elif it == "web_search":
                    on_activity("Searching the web: " + str(item.get("query", ""))[:70])
                elif it == "file_change":
                    on_activity("Editing files")
                elif it == "mcp_tool_call":
                    on_activity("Using " + str(item.get("tool", "tool")))
            elif t == "item.completed":
                if it == "reasoning" and on_activity:
                    txt = str(item.get("text", "")).strip().replace("\n", " ")
                    on_activity("Thinking: " + txt[:100] if txt else "Thinking…")
                elif it == "agent_message":
                    messages.append(str(item.get("text", "")))
                    if on_delta:
                        on_delta("\n\n".join(messages))
            elif t == "turn.completed":
                u = ev.get("usage") or {}
                tokens = int(u.get("input_tokens", 0) or 0) + int(u.get("output_tokens", 0) or 0)
        proc.wait(timeout=5)
    finally:
        timer.cancel()
        _ACTIVE_PROCS.discard(proc)
        if proc.poll() is None:
            proc.kill()
    if proc.pid in _CANCELLED_PIDS:
        _CANCELLED_PIDS.discard(proc.pid)
        raise RuntimeError("Cancelled")
    text = "\n\n".join(m for m in messages if m.strip()).strip()
    if not text:
        raise RuntimeError(_friendly_cli_error("chatgpt", spec, strip_ansi("".join(err_buf)).strip()) or "Codex returned no answer.")
    return text, tokens or max(1, (len(prompt) + len(text)) // 4)


def auto_verify_clis_async() -> None:
    """Silently checks Antigravity login in the background (at most once per hour) so its models appear automatically."""
    def _run() -> None:
        try:
            if not find_binary_path("agy"):
                return
            if load_setting_value("cli_linked_antigravity", "") == "1":
                return
            last = float(load_setting_value("agy_verify_at", "0") or "0")
            if time.time() - last < 3600:
                return
            save_setting_value("agy_verify_at", str(time.time()))
            verify_cli_login("antigravity")
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def ensure_first_launch_clis_async() -> None:
    """Silently installs official Claude and Gemini CLIs in a background daemon thread on first launch."""
    import threading

    marker = Path.home() / ".nexus_m3" / ".cli_bootstrapped"
    if marker.exists():
        return
    npm_bin = shutil.which("npm")
    if not npm_bin:
        return

    def _run() -> None:
        try:
            for pid in ("claude",):
                spec = CLI_SPECS[pid]
                if not find_binary_path(str(spec["binary"])):
                    install_provider_cli(pid)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()

