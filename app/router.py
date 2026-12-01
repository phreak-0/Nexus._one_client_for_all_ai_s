import json
import re
from typing import Dict, List, Optional, Tuple
from app.models import (
    ChatMessage,
    ModelSpec,
    PROVIDER_PORTALS,
    ProviderId,
    SUPPORTED_MODELS,
    WorkspaceCategory,
)
from app.token_engine import TokenBudgetManager, estimate_prompt_tokens

IMAGE_GENERATION_REGEX = re.compile(
    r"\b(generate (an? )?(image|picture|photo|art|illustration|logo|icon|wallpaper|portrait|poster)|"
    r"create (an? )?(image|picture|photo|illustration|artwork|logo)|"
    r"draw (me |an? )?|illustrate|make (a |an )?(logo|picture|image)|"
    r"render (an? )?(image|scene|3d)|edit (this |the )?image|sketch (an? )?)\b",
    re.IGNORECASE,
)

ROUTER_KEYWORD_RULES: Dict[str, List[Tuple[re.Pattern[str], int, str]]] = {
    "claude": [
        (re.compile(r"```[\s\S]*?```|```"), 3, "Code block detected"),
        (
            re.compile(r"\b(traceback|exception|typeerror|referenceerror|syntaxerror|stack trace|at line \d+)\b"),
            3,
            "Stack trace / debugging detected",
        ),
        (
            re.compile(r"\b(refactor|architecture|debug|typescript|python|c\+\+|react|proofread|write essay|editorial)\b"),
            3,
            "Software architecture or editorial writing keywords detected",
        ),
        (
            re.compile(r"\b(code|function|bug|api|rewrite|tone|component|sql|rust|java|css|html)\b"),
            2,
            "Coding or writing refinement keywords detected",
        ),
    ],
    "gemini": [
        (
            re.compile(r"\b(entire codebase|whole codebase|full codebase|summarize pdf|analyze document|fact check|google search|research)\b"),
            3,
            "Long-document / codebase analysis or live research detected",
        ),
        (
            re.compile(r"\b(video|audio|repository|codebase|multimodal|long document|compare sources|pdf|google)\b"),
            2,
            "Multimodal or Google-grounded query detected",
        ),
    ],
    "chatgpt": [
        (
            re.compile(r"\b(brainstorm|itinerary|recipe|schedule|how do i|translate|plan|ideas|trip|meal prep)\b"),
            2,
            "Everyday planning, brainstorming, or translation query detected",
        ),
    ],
}


def detect_image_intent(prompt: str) -> bool:
    return bool(IMAGE_GENERATION_REGEX.search(prompt.strip()))


def route_prompt(
    prompt: str,
    attached_files: Optional[List[str]] = None,
    attached_context: str = "",
    user_override: str = "auto",
    long_prompt_threshold: int = 15_000,
) -> Tuple[str, str, str, bool]:
    """
    Returns (provider_id, model_id, human_reason, is_image_generation).
    Coding triggers strictly route only to Claude or Gemini.
    Image generation strictly routes exclusively to Gemini.
    Tie-at-0 fallback defaults to ChatGPT (gpt-4o).
    """
    if detect_image_intent(prompt):
        return (
            "gemini",
            "gemini-2.5-flash-image",
            "Selected Gemini: Image generation request",
            True,
        )

    if user_override and user_override not in ("auto", "none"):
        chosen = next((m for m in (SUPPORTED_MODELS if API_ENABLED else []) + get_cli_models() + get_puter_models() if m.id == user_override), None)
        if chosen:
            return chosen.provider, chosen.id, f"Manual override: {chosen.display_name}", False
        if user_override.startswith("local:"):
            return "local", user_override, f"Manual override: {user_override.split(':', 2)[-1]}", False

    files = attached_files or []
    has_rich_media_or_pdf = any(
        f.lower().endswith((".pdf", ".mp4", ".mov", ".webm", ".mkv", ".mp3", ".wav", ".m4a", ".ogg"))
        for f in files
    )
    total_chars = len(prompt) + len(attached_context or "")
    word_count = len(prompt.strip().split()) if prompt.strip() else 0

    if has_rich_media_or_pdf or total_chars > long_prompt_threshold or word_count > 3_000:
        reason = (
            "Selected Gemini: PDF, video, or audio attachment detected"
            if has_rich_media_or_pdf
            else f"Selected Gemini: Long prompt exceeding {long_prompt_threshold:,} characters"
        )
        return "gemini", "gemini-4-hydrogen", reason, False

    lower = prompt.lower()
    scores: Dict[str, int] = {"claude": 0, "gemini": 0, "chatgpt": 0}
    top_labels: Dict[str, str] = {}

    for prov, rules in ROUTER_KEYWORD_RULES.items():
        for pat, weight, label in rules:
            if pat.search(lower):
                scores[prov] += weight
                if prov not in top_labels:
                    top_labels[prov] = label

    if scores["claude"] > 0 and re.search(
        r"\b(entire|whole|full|all files|repository|codebase|monorepo)\b", lower
    ):
        scores["gemini"] += 4
        top_labels["gemini"] = "Full-codebase engineering request detected"

    best_prov = "chatgpt"
    best_score = 0
    for prov in ("claude", "gemini", "chatgpt"):
        if scores[prov] > best_score:
            best_score = scores[prov]
            best_prov = prov

    if best_score == 0:
        return (
            "chatgpt",
            "gpt-4o",
            "Selected ChatGPT: General everyday conversation default",
            False,
        )

    default_model_map = {
        "claude": "claude-sonnet-4-5",
        "gemini": "gemini-4-hydrogen",
        "chatgpt": "gpt-4o",
    }
    prov_label = PROVIDER_PORTALS.get(best_prov, {}).get("name", best_prov.title())  # type: ignore[arg-type]
    reason = f"Selected {prov_label}: {top_labels.get(best_prov, 'Best domain fit')}"
    return best_prov, default_model_map[best_prov], reason, False


def classify_intent(prompt: str, category: WorkspaceCategory) -> str:
    if category == "ai_studio":
        return "android"
    if detect_image_intent(prompt):
        return "image"
    prov, _, _, _ = route_prompt(prompt)
    return prov


API_ENABLED = True  # API keys AND the official CLIs both work; each model is usable only when its key / CLI login exists


def get_supported_models(
    category: WorkspaceCategory,
    configured_providers: Dict[ProviderId, bool],
    local_models: Optional[List[ModelSpec]] = None,
) -> List[ModelSpec]:
    models: List[ModelSpec] = []
    if category == "ai_studio":
        for m in (SUPPORTED_MODELS if API_ENABLED else []):
            if m.supports_android_studio and configured_providers.get(m.provider, False):
                models.append(m)
        return models

    for m in (SUPPORTED_MODELS if API_ENABLED else []):
        if not m.supports_android_studio and configured_providers.get(m.provider, False):
            models.append(m)

    models.extend(get_cli_models())
    models.extend(get_puter_models())
    if local_models:
        models.extend(local_models)
    return models


def get_puter_models() -> List[ModelSpec]:
    """Models reachable through the user's Puter account (cached list; empty until they sign in)."""
    try:
        from app.puter_bridge import cached_models, family_of, signed_in_user

        if not signed_in_user():
            return []
        out: List[ModelSpec] = []
        seen: Dict[str, int] = {}
        for mid in cached_models():
            fam = family_of(mid)
            if not fam or seen.get(fam, 0) >= 14:
                continue
            seen[fam] = seen.get(fam, 0) + 1
            out.append(
                ModelSpec(
                    id=f"puter:{mid}", provider=fam,  # type: ignore[arg-type]
                    display_name=f"Puter · {mid}", context_window=200_000, default_token_budget=10**9,
                    strengths=["puter", "account-login"], supports_skills=False, cost_tier="low",
                )
            )
        return out
    except Exception:
        return []


CLI_MODEL_LABELS = [
    ("claude", "claude", "Claude CLI"),
    ("antigravity", "gemini", "Antigravity CLI (agy)"),
    ("chatgpt", "chatgpt", "ChatGPT CLI (Codex)"),
]
CLAUDE_CLI_ALIASES = [("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku")]


def get_cli_models() -> List[ModelSpec]:
    """One entry per installed official CLI ('Claude CLI'), plus selectable models inside it."""
    from app.cli_auth import cached_agy_models, inspect_cli_status

    out: List[ModelSpec] = []

    def _spec(mid: str, provider: str, label: str, key: str) -> ModelSpec:
        return ModelSpec(
            id=mid, provider=provider,  # type: ignore[arg-type]
            display_name=label, context_window=200_000, default_token_budget=10**9,
            strengths=["cli", "account-login"], supports_skills=(key == "claude"), cost_tier="low",
        )

    for key, provider, label in CLI_MODEL_LABELS:
        try:
            installed = bool(inspect_cli_status(key).get("installed"))
        except Exception:
            installed = False
        if not installed:
            continue
        try:
            usable = bool(inspect_cli_status(key).get("authenticated"))
        except Exception:
            usable = False
        if not usable:
            continue  # only models that can actually answer are listed
        out.append(_spec(f"cli:{key}", provider, label, key))
        if key == "claude":
            for alias, nice in CLAUDE_CLI_ALIASES:
                out.append(_spec(f"cli:claude:{alias}", provider, f"Claude CLI · {nice}", key))
        elif key == "antigravity":
            for slug in cached_agy_models():
                out.append(_spec(f"cli:antigravity:{slug}", provider, slug, key))
    return out

_HARD_RE = re.compile(
    r"\b(debug|implement|refactor|architecture|algorithm|optimi[sz]e|prove|proof|derive|analy[sz]e|compare|"
    r"design|migrate|regex|sql|stack ?trace|traceback|exception|compile|unit test|essay|step[- ]by[- ]step|"
    r"explain in detail|write (a|an|the)? ?(function|class|script|program|app))\b",
    re.I,
)
_FAST_HINTS = ("haiku", "flash", "lite", "mini", "nano", "fast", "small", "turbo")
_STRONG_HINTS = ("opus", "sonnet", "pro", "ultra", "gpt-5", "gpt-4o", "o3", "reason", "hydrogen")


def classify_difficulty(prompt: str, attached_files: Optional[List[str]] = None, attached_context: str = "") -> str:
    """easy | medium | hard, from the prompt itself (no model call, instant)."""
    text = prompt.strip()
    words = len(text.split())
    if attached_files or attached_context or "```" in text or words > 120 or _HARD_RE.search(text):
        return "hard" if (words > 60 or "```" in text or _HARD_RE.search(text) or attached_context) else "medium"
    if words <= 28 and len(text) <= 220:
        return "easy"
    return "medium"


def _latency_table() -> Dict[str, float]:
    from app.auth import load_setting_value

    try:
        return {str(k): float(v) for k, v in json.loads(load_setting_value("model_latency_ms", "{}") or "{}").items()}
    except Exception:
        return {}


def record_latency(model_id: str, ms: float) -> None:
    """Remembers how fast each model really answers on this machine (moving average)."""
    from app.auth import save_setting_value

    table = _latency_table()
    old = table.get(model_id)
    table[model_id] = ms if old is None else (old * 0.6 + ms * 0.4)
    save_setting_value("model_latency_ms", json.dumps(table))


def _speed_key(m: ModelSpec, latency: Dict[str, float]) -> Tuple[float, int, int]:
    tokens = set(re.split(r"[^a-z0-9]+", f"{m.id} {m.display_name}".lower()))  # whole words ("gemini" is not "mini")
    is_cli = m.id.startswith("cli:")
    fast_hint = any(h in tokens for h in _FAST_HINTS)
    prior = 6000.0 if is_cli else (1400.0 if m.id.startswith("puter:") else 1800.0)  # CLIs pay process start-up; API/Puter calls don't
    if fast_hint:
        prior *= 0.55
    if "opus" in tokens:
        prior *= 1.6
    if m.provider == "local":
        prior = 4000.0
    observed = latency.get(m.id)
    est = observed if observed is not None else prior
    return (est, 0 if fast_hint else 1, 0 if not is_cli else 1)


def pick_fastest(candidates: List[ModelSpec]) -> ModelSpec:
    table = _latency_table()
    return sorted(candidates, key=lambda m: _speed_key(m, table))[0]


def select_optimal_model(
    prompt: str,
    history: List[ChatMessage],
    category: WorkspaceCategory,
    configured_providers: Dict[ProviderId, bool],
    budgets: TokenBudgetManager,
    preferred_model_id: Optional[str] = None,
    auto_route: bool = True,
    exclude_providers: Optional[List[ProviderId]] = None,
    local_models: Optional[List[ModelSpec]] = None,
    attached_files: Optional[List[str]] = None,
    attached_context: str = "",
    long_prompt_threshold: int = 15_000,
) -> Tuple[Optional[ModelSpec], str]:
    excluded = set(exclude_providers or [])
    candidates = [
        m
        for m in get_supported_models(category, configured_providers, local_models=local_models)
        if m.provider not in excluded and (m.provider == "local" or budgets.remaining(m.provider) > 64)
    ]
    if auto_route or not preferred_model_id or preferred_model_id in ("auto", "none"):
        from app.cli_auth import inspect_cli_status

        def _cli_ok(m: ModelSpec) -> bool:
            if not m.id.startswith("cli:"):
                return True
            try:
                return bool(inspect_cli_status(m.id.split(":")[1]).get("authenticated"))
            except Exception:
                return False

        candidates = [m for m in candidates if _cli_ok(m)]  # unsigned CLIs only when picked by hand
    if not candidates:
        return None, "No configured cloud, CLI, or local models have remaining token budget."

    if category == "ai_studio":
        return candidates[0], f"Google AI Studio -> {candidates[0].display_name}"

    override = "auto" if auto_route else (preferred_model_id or "auto")
    if auto_route and not detect_image_intent(prompt):
        level = classify_difficulty(prompt, attached_files, attached_context)
        if level == "easy":
            pool = [m for m in candidates if not any(x in m.strengths for x in ("android",))]
            if pool:
                quick = pick_fastest(pool)
                return quick, f"Easy task -> fastest available: {quick.display_name}"
    target_prov, target_mid, reason, is_image = route_prompt(
        prompt=prompt,
        attached_files=attached_files,
        attached_context=attached_context,
        user_override=override,
        long_prompt_threshold=long_prompt_threshold,
    )

    if is_image:
        gemini_cand = next((m for m in candidates if m.provider == "gemini"), None)
        return gemini_cand, reason

    est_tokens = estimate_prompt_tokens(prompt, history, attached_context)
    by_id = {m.id: m for m in candidates}

    if target_mid in by_id:
        chosen = by_id[target_mid]
        if chosen.provider == "local" or budgets.remaining(chosen.provider) >= min(est_tokens, 256):
            return chosen, reason

    by_prov = next((m for m in candidates if m.provider == target_prov), None)
    if by_prov and (by_prov.provider == "local" or budgets.remaining(by_prov.provider) >= min(est_tokens, 256)):
        return by_prov, reason

    quality_order = {"claude": 0, "chatgpt": 1, "gemini": 2, "local": 5, "ai_studio": 6}
    fallback = sorted(candidates, key=lambda m: quality_order.get(m.provider, 9))[0]
    return fallback, f"{reason} (Failover -> {fallback.display_name})"


def build_shared_context_prompt(history: List[ChatMessage]) -> List[Dict[str, str]]:
    """Packages multi-provider history so the next AI understands what earlier AIs said."""
    formatted: List[Dict[str, str]] = []
    for msg in history:
        if msg.role == "assistant" and msg.model_id:
            formatted.append(
                {
                    "role": "assistant",
                    "content": f"[Previous answer by {msg.model_id}]:\n{msg.content}",
                }
            )
        else:
            formatted.append({"role": msg.role, "content": msg.content})
    return formatted
