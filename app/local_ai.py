import json
import os
import platform
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
from app.models import ModelSpec

_SAFE_MODEL_TAG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,120}$")


@dataclass
class DetectedRuntime:
    id: str
    name: str
    endpoint: str
    running: bool
    installed_cli: bool
    models: List[str]


def _get_json(url: str, timeout: float = 0.9) -> Optional[Dict[str, object]]:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def is_valid_model_tag(tag: str) -> bool:
    return bool(_SAFE_MODEL_TAG_RE.match(tag.strip()))


def detect_local_runtimes() -> Tuple[List[DetectedRuntime], List[ModelSpec]]:
    """Probes Ollama, LM Studio, and llama.cpp/LocalAI on localhost."""
    ollama_cli = bool(shutil.which("ollama"))
    runtimes: List[DetectedRuntime] = []
    discovered_models: List[ModelSpec] = []

    # 1. Ollama (127.0.0.1:11434)
    ollama_data = _get_json("http://127.0.0.1:11434/api/tags")
    ollama_models: List[str] = []
    if ollama_data and isinstance(ollama_data.get("models"), list):
        for entry in ollama_data["models"]:  # type: ignore[index]
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                mname = entry["name"]
                ollama_models.append(mname)
                discovered_models.append(
                    ModelSpec(
                        id=f"local:ollama:{mname}",
                        provider="local",
                        display_name=f"Local · {mname}",
                        context_window=32_768,
                        default_token_budget=1_000_000,
                        strengths=["local", "general", "coding", "basic"],
                        cost_tier="low",
                        local_endpoint="http://127.0.0.1:11434/api/chat",
                        local_backend="ollama",
                    )
                )
    runtimes.append(
        DetectedRuntime(
            id="ollama",
            name="Ollama",
            endpoint="http://127.0.0.1:11434",
            running=ollama_data is not None,
            installed_cli=ollama_cli,
            models=ollama_models,
        )
    )

    # 2. LM Studio (127.0.0.1:1234)
    lms_data = _get_json("http://127.0.0.1:1234/v1/models")
    lms_models: List[str] = []
    if lms_data and isinstance(lms_data.get("data"), list):
        for entry in lms_data["data"]:  # type: ignore[index]
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                mid = entry["id"]
                lms_models.append(mid)
                discovered_models.append(
                    ModelSpec(
                        id=f"local:lmstudio:{mid}",
                        provider="local",
                        display_name=f"LM Studio · {mid}",
                        context_window=32_768,
                        default_token_budget=1_000_000,
                        strengths=["local", "general", "coding"],
                        cost_tier="low",
                        local_endpoint="http://127.0.0.1:1234/v1/chat/completions",
                        local_backend="openai",
                    )
                )
    runtimes.append(
        DetectedRuntime(
            id="lmstudio",
            name="LM Studio",
            endpoint="http://127.0.0.1:1234",
            running=lms_data is not None,
            installed_cli=False,
            models=lms_models,
        )
    )

    # 3. llama.cpp / LocalAI (127.0.0.1:8080)
    lcpp_data = _get_json("http://127.0.0.1:8080/v1/models")
    lcpp_models: List[str] = []
    if lcpp_data and isinstance(lcpp_data.get("data"), list):
        for entry in lcpp_data["data"]:  # type: ignore[index]
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                mid = entry["id"]
                lcpp_models.append(mid)
                discovered_models.append(
                    ModelSpec(
                        id=f"local:llamacpp:{mid}",
                        provider="local",
                        display_name=f"llama.cpp · {mid}",
                        context_window=32_768,
                        default_token_budget=1_000_000,
                        strengths=["local", "general"],
                        cost_tier="low",
                        local_endpoint="http://127.0.0.1:8080/v1/chat/completions",
                        local_backend="openai",
                    )
                )
    runtimes.append(
        DetectedRuntime(
            id="llamacpp",
            name="llama.cpp / LocalAI",
            endpoint="http://127.0.0.1:8080",
            running=lcpp_data is not None,
            installed_cli=bool(shutil.which("llama-server")),
            models=lcpp_models,
        )
    )

    return runtimes, discovered_models


def start_ollama_daemon() -> Tuple[bool, str]:
    exe = shutil.which("ollama")
    if not exe:
        return False, "Ollama CLI is not installed yet."
    try:
        kwargs: Dict[str, object] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
        }
        if platform.system().lower() == "windows":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([exe, "serve"], **kwargs)  # type: ignore[arg-type]
        return True, "Started Ollama background server on http://127.0.0.1:11434."
    except Exception as exc:
        return False, f"Could not start Ollama: {exc}"


def pull_ollama_model(model_tag: str, on_line: Callable[[str], None]) -> Tuple[bool, str]:
    cleaned = model_tag.strip()
    if not is_valid_model_tag(cleaned):
        return False, "Invalid model name. Use characters like llama3.2:3b or qwen2.5-coder:7b."

    exe = shutil.which("ollama")
    if not exe:
        return False, "Ollama is not installed. Click 'Install Ollama' first."

    on_line(f"Running: ollama pull {cleaned}")
    try:
        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        proc = subprocess.Popen(
            [exe, "pull", cleaned],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw_line).strip()
            if line:
                on_line(line)
        code = proc.wait()
        if code == 0:
            return True, f"Installed {cleaned} locally."
        return False, f"ollama pull exited with code {code}."
    except Exception as exc:
        return False, f"Failed to pull {cleaned}: {exc}"


def install_ollama_runtime(on_line: Callable[[str], None]) -> Tuple[bool, str]:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        winget = shutil.which("winget")
        if not winget:
            return False, "winget was not found. Opening ollama.com/download in your browser."
        on_line("Installing Ollama via winget (Ollama.Ollama)...")
        try:
            proc = subprocess.Popen(
                [
                    winget,
                    "install",
                    "-e",
                    "--id",
                    "Ollama.Ollama",
                    "--accept-package-agreements",
                    "--accept-source-agreements",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if line:
                    on_line(line)
            code = proc.wait()
            if code == 0:
                return True, "Ollama installed. Click 'Refresh' or 'Start Ollama' next."
            return False, f"winget exited with code {code}."
        except Exception as exc:
            return False, f"winget install failed: {exc}"

    if sys_name == "linux":
        pacman = shutil.which("pacman")
        if pacman and shutil.which("pkexec"):
            on_line("Detected Arch Linux. Installing ollama via pkexec pacman -S --noconfirm ollama...")
            try:
                proc = subprocess.Popen(
                    ["pkexec", pacman, "-S", "--noconfirm", "ollama"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.strip()
                    if line:
                        on_line(line)
                code = proc.wait()
                if code == 0:
                    return True, "Ollama installed cleanly via pacman."
            except Exception as exc:
                on_line(f"pkexec install failed: {exc}")

        on_line("To install Ollama on Linux, run: curl -fsSL https://ollama.com/install.sh | sh")
        return False, "Automatic elevation skipped. Run: curl -fsSL https://ollama.com/install.sh | sh"

    return False, "Download Ollama directly from https://ollama.com/download."
