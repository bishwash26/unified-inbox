"""Which AI model writes the summaries and draft replies.

Set on the server with environment variables:
- AGENT_PROVIDER: anthropic | openai | none. Empty picks whichever API key is set, or none.
- AGENT_MODEL: empty uses the provider's cheapest current model (below).
- ANTHROPIC_API_KEY or OPENAI_API_KEY.

"none" (or no key) uses simple rules: free, and still links channels and finds questions.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .config import Settings

PROVIDERS = {
    # Claude Haiku 5.5: $0.10 / $0.50 per million input / output tokens (prompts up to 100K tokens)
    "anthropic": {"label": "Anthropic", "default_model": "claude-haiku-5-5"},
    "openai": {"label": "OpenAI", "default_model": "gpt-5.4-nano"},
    "none": {"label": "Simple rules (no model)", "default_model": ""},
}


@dataclass
class ProviderConfig:
    provider: str  # anthropic | openai | none
    model: str = ""
    api_key: str = ""

    @property
    def label(self) -> str:
        return PROVIDERS.get(self.provider, {}).get("label", self.provider)

    @property
    def uses_model(self) -> bool:
        return self.provider in ("anthropic", "openai") and bool(self.api_key)


def current(settings: Settings) -> ProviderConfig:
    provider = settings.agent_provider.strip().lower()
    if not provider:
        provider = "anthropic" if settings.anthropic_api_key_set else "openai" if settings.openai_api_key_set else "none"
    if provider not in ("anthropic", "openai"):
        return ProviderConfig("none")
    key = os.getenv("ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY", "")
    return ProviderConfig(provider, settings.agent_model or PROVIDERS[provider]["default_model"], key)
