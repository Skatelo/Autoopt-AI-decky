"""Settings, API keys and per-game state. Everything is written with mode 0600."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import tempfile
import urllib.parse
from pathlib import Path

PROVIDERS = ("gemini", "openai", "claude", "deepseek", "openrouter")
KEYED_SEARCH = ("tinyfish", "tavily", "brave")  # in the order "auto" tries them
SEARCH_PROVIDERS = ("auto", *KEYED_SEARCH, "duckduckgo")
OPENROUTER_URL = "https://openrouter.ai/api/v1"

ENV_AI_KEYS = {
    "GEMINI_API_KEY": "gemini",
    "GOOGLE_API_KEY": "gemini",
    "OPENAI_API_KEY": "openai",
    "ANTHROPIC_API_KEY": "claude",
    "CLAUDE_API_KEY": "claude",
    "DEEPSEEK_API_KEY": "deepseek",
    "OPENROUTER_API_KEY": "openrouter",
    "CUSTOM_API_KEY": "openrouter",
}
ENV_SEARCH_KEYS = {
    "TINYFISH_API_KEY": "tinyfish",
    "TAVILY_API_KEY": "tavily",
    "BRAVE_API_KEY": "brave",
    "BRAVE_SEARCH_API_KEY": "brave",
}


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Replace ``path`` in one step so a crash or full disk never truncates it."""
    fd, tmp = tempfile.mkstemp(prefix=".autoopt-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def load_json(path: Path) -> dict:
    """Read a JSON object. A damaged file is set aside instead of crashing the plugin."""
    try:
        data = json.loads(path.read_text("utf-8"))
        if isinstance(data, dict):
            return data
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        pass
    try:
        os.replace(path, path.with_suffix(path.suffix + ".corrupt"))
    except OSError:
        pass
    return {}


def clean_secret(value: object) -> str:
    """Strip what gets copied along with a key; reject anything that could not be sent as a header."""
    text = str(value or "").strip(" \t\r\n\"'`\u00a0\u200b\u200e\u200f\u2060\ufeff")
    if len(text) > 512 or not text.isascii() or not text.isprintable() or " " in text:
        raise ValueError("The API key contains spaces or invalid characters. Paste only the key.")
    return text


def check_base_url(value: str) -> str:
    """Require HTTPS, except for servers on the local machine or LAN."""
    url = value.strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "https" and host:
        return url
    if parts.scheme == "http" and host:
        try:
            address = ipaddress.ip_address(host)
            local = address.is_private or address.is_loopback
        except ValueError:
            local = host == "localhost" or host.endswith(".local")
        if local:
            return url
    raise ValueError("Endpoint must use https:// (http:// is allowed only on your local network)")


class Settings:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / "settings.json"
        saved = load_json(self.path)

        def pick(name, allowed, default):
            return saved[name] if saved.get(name) in allowed else default

        def strings(name):
            value = saved.get(name)
            return {k: v for k, v in value.items() if isinstance(v, str)} if isinstance(value, dict) else {}

        self.auto_optimize = saved.get("auto_optimize") is not False
        self.web_search = saved.get("web_search") is not False
        self.driver = saved.get("driver") is not False
        self.updates = saved.get("updates") is not False
        self.provider = pick("provider", PROVIDERS, "gemini")
        self.search_provider = pick("search_provider", SEARCH_PROVIDERS, "auto")
        self.models = strings("models")
        self.api_keys = strings("api_keys")
        self.search_keys = strings("search_keys")
        self.keys_env_hash = str(saved.get("keys_env_hash") or "")
        try:
            self.base_url = check_base_url(str(saved.get("base_url") or OPENROUTER_URL))
        except ValueError:
            self.base_url = OPENROUTER_URL
        if self.path.exists():
            os.chmod(self.path, 0o600)

    def save(self) -> None:
        fields = (
            "auto_optimize", "web_search", "driver", "updates", "provider", "search_provider", "models",
            "api_keys", "search_keys", "base_url", "keys_env_hash",
        )
        data = {name: getattr(self, name) for name in fields}
        atomic_write(self.path, json.dumps(data, indent=2).encode())

    def secrets(self) -> list[str]:
        return [key for key in (*self.api_keys.values(), *self.search_keys.values()) if key]

    def redact(self, text: str) -> str:
        for secret in self.secrets():
            text = text.replace(secret, "[redacted]")
        return text

    def ready(self) -> bool:
        """Local OpenAI-compatible servers usually need no key."""
        if self.api_keys.get(self.provider):
            return True
        return self.provider == "openrouter" and self.base_url != OPENROUTER_URL

    def google_search(self) -> bool:
        """Gemini can search by itself, but only on a paid plan."""
        return self.web_search and self.provider == "gemini" and self.search_provider == "auto"

    def public(self) -> dict:
        """What the UI may see: never a key, only its last four characters."""

        def hint(key: str) -> str:
            return f"\u2022\u2022\u2022\u2022{key[-4:]}" if len(key) >= 12 else "saved"

        return {
            "auto_optimize": self.auto_optimize,
            "web_search": self.web_search,
            "driver": self.driver,
            "updates": self.updates,
            "provider": self.provider,
            "search_provider": self.search_provider,
            "models": dict(self.models),
            "base_url": self.base_url,
            "key_hints": {k: hint(v) for k, v in self.api_keys.items() if v},
            "search_key_hints": {k: hint(v) for k, v in self.search_keys.items() if v},
            "ready": self.ready(),
        }

    def update(self, payload: dict) -> None:
        """Apply values from the settings form. Everything is checked before anything changes."""
        provider = payload.get("provider", self.provider)
        search_provider = payload.get("search_provider", self.search_provider)
        if provider not in PROVIDERS or search_provider not in SEARCH_PROVIDERS:
            raise ValueError("Unknown provider")
        api_key = clean_secret(payload.get("api_key"))
        search_key = clean_secret(payload.get("search_key"))
        model = str(payload.get("model") or "").strip()
        if len(model) > 200 or not model.isprintable():
            raise ValueError("Invalid model name")
        base_url = check_base_url(str(payload.get("base_url") or self.base_url))
        if search_key and search_provider not in KEYED_SEARCH:
            raise ValueError("Choose TinyFish, Tavily or Brave Search before entering a search key")
        # A key belongs to the server it was entered for.
        moved = provider == "openrouter" and base_url != self.base_url
        keyless = provider == "openrouter" and base_url != OPENROUTER_URL
        if not (api_key or keyless or (self.api_keys.get(provider) and not moved)):
            raise ValueError("No API key arrived. Type or paste the AI API key first.")

        before = {**vars(self), "models": dict(self.models), "api_keys": dict(self.api_keys), "search_keys": dict(self.search_keys)}
        if moved and not api_key:
            self.api_keys.pop("openrouter", None)
        self.provider, self.search_provider, self.base_url = provider, search_provider, base_url
        self.models[provider] = model
        if api_key:
            self.api_keys[provider] = api_key
        if search_key:
            self.search_keys[search_provider] = search_key
        try:
            self.save()
        except OSError:
            vars(self).update(before)  # never show a key as saved when it is not
            raise

    def import_keys_env(self) -> list[str]:
        """Import ``keys.env`` when its content changed. Returns the names imported."""
        path = self.folder / "keys.env"
        try:
            raw = path.read_bytes()
        except OSError:
            return []
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        digest = hashlib.sha256(raw).hexdigest()
        if digest == self.keys_env_hash:
            return []  # keys edited in the UI since then must win

        values = {}
        for line in raw.decode("utf-8-sig", "replace").splitlines():
            name, separator, value = line.strip().removeprefix("export ").partition("=")
            if separator and not name.lstrip().startswith("#"):
                values[name.strip().upper()] = value.strip().strip("\"'")

        imported = []
        first_provider = None
        for name, value in values.items():
            if not value:
                continue
            try:
                if name in ENV_AI_KEYS:
                    provider = ENV_AI_KEYS[name]
                    self.api_keys[provider] = clean_secret(value)
                    first_provider = first_provider or provider
                elif name in ENV_SEARCH_KEYS:
                    provider = ENV_SEARCH_KEYS[name]
                    self.search_keys[provider] = clean_secret(value)
                elif name == "CUSTOM_BASE_URL":
                    self.base_url = check_base_url(value)
                else:
                    continue
                imported.append(name)
            except ValueError:
                continue
        wanted = values.get("AI_PROVIDER", "").lower()
        if wanted in PROVIDERS:
            self.provider = wanted
        elif first_provider and not self.api_keys.get(self.provider):
            self.provider = first_provider
        if values.get("AI_MODEL"):
            self.models[self.provider] = values["AI_MODEL"][:200]
        if values.get("SEARCH_PROVIDER", "").lower() in SEARCH_PROVIDERS:
            self.search_provider = values["SEARCH_PROVIDER"].lower()
        self.keys_env_hash = digest
        self.save()
        return imported


class GameStore:
    """``optimized_games.json``: one record per game plus the known install list."""

    def __init__(self, folder: Path):
        self.path = folder / "optimized_games.json"
        saved = load_json(self.path)
        games = saved.get("games")
        self.games: dict[str, dict] = (
            {k: v for k, v in games.items() if isinstance(v, dict)} if isinstance(games, dict) else {}
        )
        known = saved.get("known")
        # None means "first run": installed games become the baseline, not a backlog.
        self.known: set[str] | None = set(map(str, known)) if isinstance(known, list) else None
        self.last = str(saved.get("last") or "")
        drivers = saved.get("drivers")
        self.drivers: dict = drivers if isinstance(drivers, dict) else {}  # the graphics drivers seen at the last start

    def save(self) -> None:
        known = None if self.known is None else sorted(self.known)
        data = {"games": self.games, "known": known, "last": self.last, "drivers": self.drivers}
        atomic_write(self.path, json.dumps(data, indent=2).encode())

    def update(self, appid: str, **fields) -> dict:
        record = self.games.setdefault(appid, {"appid": appid})
        record.update(fields)
        self.last = appid
        self.save()
        return record
