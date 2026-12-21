"""Which AI model writes the summaries, and the API key for it.

The desktop app asks for these on its first screen. The provider and model go in settings.json in the app's
data folder. The key goes in the operating system's keychain (macOS Keychain, Windows Credential Manager, or the
Secret Service on Linux) through `keyring`. When no keychain is available (some Linux setups), it falls back to
a file readable only by the current user, and the Settings page says so.

A hosted server doesn't use any of this: it reads AGENT_PROVIDER, AGENT_MODEL and ANTHROPIC_API_KEY or
OPENAI_API_KEY from the environment.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from .config import Settings

log = logging.getLogger(__name__)

KEYRING_SERVICE = "unified-inbox"

PROVIDERS = {
    "anthropic": {"label": "Anthropic (Claude)", "default_model": "claude-opus-5-5", "key_hint": "sk-ant-...",
                  "key_url": "https://platform.claude.com/settings/keys"},
    "openai": {"label": "OpenAI", "default_model": "gpt-5.5", "key_hint": "sk-...",
               "key_url": "https://platform.openai.com/api-keys"},
    "none": {"label": "No model: simple rules only", "default_model": "", "key_hint": "", "key_url": ""},
}


@dataclass
class ProviderConfig:
    provider: str  # anthropic | openai | none
    model: str = ""
    api_key: str = ""
    key_storage: str = ""  # keychain | file | env | ""

    @property
    def label(self) -> str:
        return PROVIDERS.get(self.provider, {}).get("label", self.provider)

    @property
    def uses_model(self) -> bool:
        return self.provider in ("anthropic", "openai") and bool(self.api_key)


class ProviderError(RuntimeError):
    pass


# ---------------- secret storage ----------------

class SecretStore:
    """Keychain first, a private file second. Tests swap in MemorySecretStore."""

    def __init__(self, data_dir: Path):
        self.file = data_dir / "api-keys.json"

    def _keyring(self):
        try:
            import keyring
            from keyring.backends import fail
        except ImportError:
            return None
        try:
            backend = keyring.get_keyring()
        except Exception:  # noqa: BLE001 - a broken keyring setup must not stop the app
            return None
        if isinstance(backend, fail.Keyring):
            return None
        return keyring

    def set(self, name: str, value: str) -> str:
        kr = self._keyring()
        if kr is not None:
            try:
                kr.set_password(KEYRING_SERVICE, name, value)
                self._file_delete(name)
                return "keychain"
            except Exception as e:  # noqa: BLE001
                log.warning("keychain unavailable (%s), saving the key to a private file", type(e).__name__)
        self._file_write(name, value)
        return "file"

    def get(self, name: str, storage: str) -> str:
        if storage == "keychain":
            kr = self._keyring()
            if kr is None:
                return ""
            try:
                return kr.get_password(KEYRING_SERVICE, name) or ""
            except Exception:  # noqa: BLE001
                return ""
        if storage == "file":
            return self._file_read().get(name, "")
        return ""

    def delete(self, name: str) -> None:
        kr = self._keyring()
        if kr is not None:
            try:
                kr.delete_password(KEYRING_SERVICE, name)
            except Exception:  # noqa: BLE001 - nothing stored there
                pass
        self._file_delete(name)

    def _file_read(self) -> dict:
        try:
            return json.loads(self.file.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def _file_write(self, name: str, value: str) -> None:
        data = self._file_read()
        data[name] = value
        self.file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        try:
            os.chmod(self.file, 0o600)
        except OSError:
            pass

    def _file_delete(self, name: str) -> None:
        data = self._file_read()
        if name in data:
            del data[name]
            self.file.unlink(missing_ok=True)
            for k, v in data.items():
                self._file_write(k, v)


class MemorySecretStore:
    def __init__(self):
        self.values: dict[str, str] = {}

    def set(self, name: str, value: str) -> str:
        self.values[name] = value
        return "keychain"

    def get(self, name: str, storage: str) -> str:
        return self.values.get(name, "")

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


_store = None
_cache: dict[str, ProviderConfig | None] = {}
_lock = threading.Lock()


def secret_store(settings: Settings):
    global _store
    if _store is None:
        _store = SecretStore(Path(settings.data_dir))
    return _store


def set_secret_store(store) -> None:
    """For tests."""
    global _store
    _store = store
    _cache.clear()


# ---------------- reading and saving the choice ----------------

def _settings_file(settings: Settings) -> Path:
    return Path(settings.data_dir) / "settings.json"


def _from_env(settings: Settings) -> ProviderConfig | None:
    provider = settings.agent_provider
    if not provider:
        provider = "anthropic" if settings.anthropic_api_key_set else "openai" if settings.openai_api_key_set else "none"
    if provider == "anthropic":
        return ProviderConfig("anthropic", settings.agent_model or PROVIDERS["anthropic"]["default_model"],
                              os.getenv("ANTHROPIC_API_KEY", ""), "env")
    if provider == "openai":
        return ProviderConfig("openai", settings.agent_model or PROVIDERS["openai"]["default_model"],
                              os.getenv("OPENAI_API_KEY", ""), "env")
    return ProviderConfig("none")


def current(settings: Settings) -> ProviderConfig | None:
    """The provider in use. None means the desktop app hasn't been set up yet."""
    if not settings.is_desktop:
        return _from_env(settings)
    path = str(_settings_file(settings))
    with _lock:
        if path in _cache:
            return _cache[path]
        try:
            d = json.loads(Path(path).read_text())
        except (OSError, json.JSONDecodeError):
            return None  # not cached: setup may happen any moment
        provider = d.get("provider", "none")
        if provider not in PROVIDERS:
            provider = "none"
        cfg = ProviderConfig(provider, d.get("model", ""), "", d.get("key_storage", ""))
        if provider != "none":
            cfg.api_key = secret_store(settings).get(provider, cfg.key_storage)
        _cache[path] = cfg
        return cfg


def save(settings: Settings, provider: str, model: str, api_key: str) -> ProviderConfig:
    if provider not in PROVIDERS:
        raise ProviderError("Pick a provider from the list")
    store = secret_store(settings)
    storage = ""
    if provider == "none":
        model = ""
    else:
        model = model.strip() or PROVIDERS[provider]["default_model"]
        storage = store.set(provider, api_key.strip())
    for other in PROVIDERS:  # keep only the key in use
        if other != provider and other != "none":
            store.delete(other)
    path = _settings_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"provider": provider, "model": model, "key_storage": storage}, indent=1))
    with _lock:
        _cache.clear()
    return current(settings)


def check_key(provider: str, model: str, api_key: str) -> None:
    """Make one free call (look up the model) so a mistyped key or model name shows up now, not later.
    Raises ProviderError with a message for the person."""
    if provider == "none":
        return
    if not api_key.strip():
        raise ProviderError("Paste your API key")
    model = model.strip() or PROVIDERS[provider]["default_model"]
    if provider == "anthropic":
        from .agent import check_anthropic_key
        check_anthropic_key(model, api_key.strip())
    elif provider == "openai":
        from .agent_openai import check_openai_key
        check_openai_key(model, api_key.strip())
