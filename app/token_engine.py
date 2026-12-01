import math
from typing import Dict, List
from app.models import ChatMessage, ModelSpec, ProviderId, SUPPORTED_MODELS

try:
    import tiktoken
    _ENC = tiktoken.get_encoding("cl100k_base")
except Exception:
    _ENC = None


def count_tokens(text: str) -> int:
    if not text:
        return 0
    if _ENC is not None:
        return len(_ENC.encode(text))
    return max(1, math.ceil(len(text) / 3.8))


def estimate_prompt_tokens(
    prompt: str,
    history: List[ChatMessage],
    attached_text: str = "",
) -> int:
    total = count_tokens(prompt) + count_tokens(attached_text) + 16
    for msg in history[-14:]:
        total += count_tokens(msg.content) + 8
    return total


class TokenBudgetManager:
    def __init__(self) -> None:
        self.budgets: Dict[ProviderId, int] = {}
        self.used: Dict[ProviderId, int] = {}
        for m in SUPPORTED_MODELS:
            if m.provider not in self.budgets:
                self.budgets[m.provider] = m.default_token_budget
                self.used[m.provider] = 0

    def remaining(self, provider: ProviderId) -> int:
        return max(0, self.budgets.get(provider, 80_000) - self.used.get(provider, 0))

    def record_usage(self, provider: ProviderId, tokens: int) -> None:
        self.used[provider] = self.used.get(provider, 0) + max(0, tokens)

    def exhaust(self, provider: ProviderId) -> None:
        self.used[provider] = self.budgets.get(provider, 80_000)

    def reset(self, provider: ProviderId | None = None) -> None:
        if provider:
            self.used[provider] = 0
        else:
            for key in list(self.used.keys()):
                self.used[key] = 0
