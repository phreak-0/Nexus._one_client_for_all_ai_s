"""Plugin store backend: download real skills, register MCP connectors, track what is installed."""
import json
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Tuple

from app.models import CLAUDE_OFFICIAL_SKILLS, ClaudeSkill

PLUGIN_DIR = Path.home() / ".nexus_m3" / "plugins"
STATE_FILE = PLUGIN_DIR / "installed.json"
SKILLS_RAW = "https://raw.githubusercontent.com/anthropics/skills/main/skills/{name}/SKILL.md"

# npm packages for MCP connectors (registered into Claude Code via `claude mcp add`)
MCP_PACKAGES: Dict[str, Tuple[str, str]] = {
    "mcp_github": ("github", "@modelcontextprotocol/server-github"),
    "mcp_filesystem": ("filesystem", "@modelcontextprotocol/server-filesystem"),
    "mcp_gdrive": ("gdrive", "@modelcontextprotocol/server-gdrive"),
    "mcp_postgres": ("postgres", "@modelcontextprotocol/server-postgres"),
    "mcp_slack": ("slack", "@modelcontextprotocol/server-slack"),
    "mcp_memory": ("memory", "@modelcontextprotocol/server-memory"),
    "mcp_puppeteer": ("puppeteer", "@modelcontextprotocol/server-puppeteer"),
    "mcp_sequential_thinking": ("sequential-thinking", "@modelcontextprotocol/server-sequential-thinking"),
}


def kind_of(sk: ClaudeSkill) -> str:
    if sk.id.startswith("anthropic_"):
        return "skill"
    if sk.id in MCP_PACKAGES:
        return "connector"
    return "builtin"


def _read() -> Dict[str, Dict[str, object]]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write(state: Dict[str, Dict[str, object]]) -> None:
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def is_installed(sk: ClaudeSkill) -> bool:
    return kind_of(sk) == "builtin" or sk.id in _read()


def skill_body(sid: str, limit: int = 6000) -> str:
    f = PLUGIN_DIR / f"{sid}.md"
    try:
        return f.read_text(encoding="utf-8")[:limit]
    except Exception:
        return ""


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:].strip()
    return text.strip()


def install_plugin(sk: ClaudeSkill) -> Tuple[bool, str]:
    kind = kind_of(sk)
    if kind == "builtin":
        return True, "Built in - nothing to download."
    if kind == "skill":
        name = sk.source_tag.rsplit("/", 1)[-1]
        url = SKILLS_RAW.format(name=name)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "NexusM3"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            return False, f"Download failed ({url}): {exc}"
        body = _strip_frontmatter(text)
        if len(body) < 40:
            return False, "Downloaded file was empty."
        PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
        (PLUGIN_DIR / f"{sk.id}.md").write_text(body, encoding="utf-8")
        st = _read()
        st[sk.id] = {"kind": "skill", "installed_at": time.time(), "source": url}
        _write(st)
        return True, f"Downloaded {name} skill from github.com/anthropics/skills."
    # connector (MCP server) -> register with Claude Code CLI
    name, pkg = MCP_PACKAGES[sk.id]
    claude = shutil.which("claude") or str(Path.home() / ".nexus_cli" / "node_modules" / ".bin" / "claude")
    if not Path(claude).exists() and not shutil.which("claude"):
        return False, "Claude CLI is not installed. Install it in Settings > CLI Tools & Auth first."
    try:
        res = subprocess.run(
            [claude, "mcp", "add", "--scope", "user", name, "--", "npx", "-y", pkg],
            capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL, check=False,
        )
    except Exception as exc:
        return False, f"Could not register connector: {exc}"
    out = (res.stderr or res.stdout or "").strip()
    if res.returncode != 0 and "already exists" not in out.lower():
        return False, out[:300] or "claude mcp add failed."
    st = _read()
    st[sk.id] = {"kind": "connector", "installed_at": time.time(), "package": pkg}
    _write(st)
    return True, f"Registered {name} with Claude CLI (runs via npx {pkg})."


def uninstall_plugin(sk: ClaudeSkill) -> Tuple[bool, str]:
    kind = kind_of(sk)
    if kind == "builtin":
        return True, "Built-in plugins can only be switched off."
    if kind == "connector":
        name, _ = MCP_PACKAGES[sk.id]
        claude = shutil.which("claude")
        if claude:
            subprocess.run([claude, "mcp", "remove", "--scope", "user", name], capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL, check=False)
    f = PLUGIN_DIR / f"{sk.id}.md"
    if f.exists():
        f.unlink()
    st = _read()
    st.pop(sk.id, None)
    _write(st)
    return True, "Removed."
