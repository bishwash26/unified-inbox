"""Settings read from environment variables. See .env.example."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    app_env: str = field(default_factory=lambda: os.getenv("APP_ENV", "development"))
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./inbox.db"))
    session_secret: str = field(default_factory=lambda: os.getenv("SESSION_SECRET", "dev-insecure-secret-change-me"))
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "http://localhost:8000"))

    # Auth: "supabase" in production, "dev" for local work (email-only login, refused when APP_ENV=production)
    auth_mode: str = field(default_factory=lambda: os.getenv("AUTH_MODE", "dev"))
    supabase_url: str = field(default_factory=lambda: os.getenv("SUPABASE_URL", "").rstrip("/"))
    supabase_anon_key: str = field(default_factory=lambda: os.getenv("SUPABASE_ANON_KEY", ""))
    supabase_jwt_secret: str = field(default_factory=lambda: os.getenv("SUPABASE_JWT_SECRET", ""))

    # Identity resolution
    default_phone_region: str = field(default_factory=lambda: os.getenv("DEFAULT_PHONE_REGION", "IN"))
    auto_merge_threshold: float = field(default_factory=lambda: float(os.getenv("AUTO_MERGE_THRESHOLD", "0.97")))
    review_threshold: float = field(default_factory=lambda: float(os.getenv("REVIEW_THRESHOLD", "0.5")))
    booking_ref_pattern: str = field(default_factory=lambda: os.getenv("BOOKING_REF_PATTERN", ""))

    # AI agent: which provider writes summaries (see app/provider.py). Empty picks whichever key is set.
    agent_provider: str = field(default_factory=lambda: os.getenv("AGENT_PROVIDER", ""))  # anthropic | openai | ""
    anthropic_api_key_set: bool = field(default_factory=lambda: bool(os.getenv("ANTHROPIC_API_KEY")))
    openai_api_key_set: bool = field(default_factory=lambda: bool(os.getenv("OPENAI_API_KEY")))
    agent_model: str = field(default_factory=lambda: os.getenv("AGENT_MODEL", ""))
    agent_effort: str = field(default_factory=lambda: os.getenv("AGENT_EFFORT", "low"))  # Claude: low | medium | high
    agent_enabled: bool = field(default_factory=lambda: _bool("AGENT_ENABLED", True))

    # WhatsApp and Instagram, connected directly through Meta (see app/meta.py)
    meta_app_secret: str = field(default_factory=lambda: os.getenv("META_APP_SECRET", ""))
    instagram_app_secret: str = field(default_factory=lambda: os.getenv("INSTAGRAM_APP_SECRET", ""))
    meta_verify_token: str = field(default_factory=lambda: os.getenv("META_VERIFY_TOKEN", ""))
    whatsapp_access_token: str = field(default_factory=lambda: os.getenv("WHATSAPP_ACCESS_TOKEN", ""))
    instagram_access_token: str = field(default_factory=lambda: os.getenv("INSTAGRAM_ACCESS_TOKEN", ""))
    meta_graph_version: str = field(default_factory=lambda: os.getenv("META_GRAPH_VERSION", "v26.0"))

    # Chatwoot (optional, instead of or beside the direct connections)
    chatwoot_base_url: str = field(default_factory=lambda: os.getenv("CHATWOOT_BASE_URL", "").rstrip("/"))
    chatwoot_account_id: str = field(default_factory=lambda: os.getenv("CHATWOOT_ACCOUNT_ID", ""))
    chatwoot_api_token: str = field(default_factory=lambda: os.getenv("CHATWOOT_API_TOKEN", ""))
    chatwoot_webhook_secret: str = field(default_factory=lambda: os.getenv("CHATWOOT_WEBHOOK_SECRET", ""))
    chatwoot_sync_merges: bool = field(default_factory=lambda: _bool("CHATWOOT_SYNC_MERGES", False))

    # Generic channels: replies are POSTed here (optional)
    outbound_webhook_url: str = field(default_factory=lambda: os.getenv("OUTBOUND_WEBHOOK_URL", ""))

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def meta_secrets(self) -> list[str]:
        return [x for x in (self.meta_app_secret, self.instagram_app_secret) if x]

    @property
    def can_send(self) -> bool:
        return bool(self.whatsapp_access_token or self.instagram_access_token or self.chatwoot_configured
                    or self.outbound_webhook_url)

    @property
    def chatwoot_configured(self) -> bool:
        return bool(self.chatwoot_base_url and self.chatwoot_account_id and self.chatwoot_api_token)

    def validate(self) -> None:
        if self.is_production:
            if self.auth_mode != "supabase":
                raise RuntimeError("AUTH_MODE must be 'supabase' when APP_ENV=production")
            if self.session_secret.startswith("dev-") or len(self.session_secret) < 32:
                raise RuntimeError("Set SESSION_SECRET to a random string of 32+ characters in production")
            if not self.supabase_url or not self.supabase_anon_key:
                raise RuntimeError("SUPABASE_URL and SUPABASE_ANON_KEY are required in production")


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    global _settings
    _settings = None
