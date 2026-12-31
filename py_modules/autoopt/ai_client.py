"""One async ``complete`` call for every supported AI provider."""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass, field

from . import net
from .search import domain_of
from .store import Settings

# Used until the provider's live model list has been read, and whenever that fails.
# DeepSeek and OpenRouter names are aliases the provider itself moves to the newest version.
DEFAULT_MODELS = {
    "gemini": "gemini-helium",
    "openai": "gpt-6.2-sol",
    "claude": "claude-sonnet-5-6",
    "deepseek": "deepseek-flash",
    "openrouter": "~google/gemini-helium-latest",
}
# For pictures of a menu, which takes dozens of them: 1 second per answer instead of 30, and 500 free requests a day
# instead of 20. Each has its own limits, so they take turns when one is busy. The normal model is never used up for this.
_PICTURE_MODELS = {"gemini": ("gemini-flash-lite-latest", "gemini-3.1-flash-lite")}
PICTURE_RETRIES = 5
# provider: (model list URL, pattern for released models of the same family, version of the default above).
# Google's own "gemini-flash-latest" is not used: it can lag behind the newest family.
_FAMILIES = {
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
        re.compile(r"(?:models/)?(gemini-(\d+)(?:\.(\d+))?-helium)"), (4, 0),
    ),
    "openai": ("https://api.openai.com/v1/models", re.compile(r"(gpt-(\d+)(?:\.(\d+))?-sol)"), (6, 2)),
    "claude": (
        "https://api.anthropic.com/v1/models?limit=1000",
        re.compile(r"(claude-sonnet-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?)"), (5, 6),
    ),
}
MODEL_CHECK_SECONDS = 24 * 3600
_newest: dict[str, tuple[str, float]] = {}  # provider: (model, time checked)
TIMEOUT = 180
PICTURE_TIMEOUT = 60
MAX_OUTPUT = 16_000


class AIError(Exception):
    """Permanent until the user changes something (model name, endpoint, request)."""


class KeyProblem(AIError):
    """The API key is missing, wrong or out of credit."""


class Unavailable(AIError):
    """Offline, rate limited or overloaded: worth retrying later, after ``wait`` seconds if the provider named a time."""

    wait = 0.0


class SearchUnavailable(Unavailable):
    """Gemini refused a request with Google Search. The free tier always does, with HTTP 429."""


@dataclass
class Answer:
    text: str
    sources: list[str] = field(default_factory=list)  # cited by the provider, not claimed by the model
    searched: bool = False
    model: str = ""


def current_models() -> dict[str, str]:
    """The model used for each provider when the user has not chosen one."""
    return {provider: _newest.get(provider, (model, 0.0))[0] for provider, model in DEFAULT_MODELS.items()}


async def _pick_model(settings: Settings) -> str:
    """The user's model, or the newest release of the default family. Never older than the default."""
    provider = settings.provider
    if settings.models.get(provider):
        return settings.models[provider]
    known = current_models()[provider]
    checked = _newest.get(provider, ("", 0.0))[1]
    if provider not in _FAMILIES or (checked and time.time() - checked < MODEL_CHECK_SECONDS):
        return known
    url, pattern, best = _FAMILIES[provider]
    model = DEFAULT_MODELS[provider]
    try:
        data = await net.request_json("GET", url, headers=_auth(provider, settings.api_keys[provider]), timeout=20)
        for item in data.get("data") or data["models"]:
            match = pattern.fullmatch(str(item.get("id") or item.get("name")))
            if match and (version := (int(match[2]), int(match[3] or 0))) > best:
                model, best = match[1], version
    except (net.NetworkError, net.HttpError, KeyError, TypeError, AttributeError):
        return known  # some keys may not list models; the real request reports real problems
    _newest[provider] = (model, time.time())
    return model


def _auth(provider: str, key: str) -> dict[str, str]:
    # Always a header, never ?key=, so it cannot end up in logged URLs.
    if provider == "gemini":
        return {"x-goog-api-key": key}
    if provider == "claude":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {key}"} if key else {}


def _request(
    settings: Settings, model: str, system: str, prompt: str, schema: dict | None, search: bool, image: bytes | None = None
):
    """Build (url, headers, body) for the selected provider."""
    provider = settings.provider
    headers = _auth(provider, settings.api_keys.get(provider, ""))
    content: str | list = prompt
    if image:  # PNG
        data = base64.b64encode(image).decode()
        text_type, picture = {
            "gemini": ("text", {"type": "image", "data": data, "mime_type": "image/png"}),
            "claude": ("text", {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}),
            "openai": ("input_text", {"type": "input_image", "image_url": f"data:image/png;base64,{data}"}),
        }.get(provider, ("text", {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}))
        content = [{"type": text_type, "text": prompt}, picture]

    if provider == "gemini":
        body = {"model": model, "input": content, "system_instruction": system, "store": False}
        if search:
            body["tools"] = [{"type": "google_search"}]
        if schema:
            body["response_format"] = {"type": "text", "mime_type": "application/json", "schema": schema}
        return "https://generativelanguage.googleapis.com/v1beta/interactions", headers, body

    if provider == "claude":
        body = {
            "model": model, "max_tokens": MAX_OUTPUT, "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        if schema:
            body["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        return "https://api.anthropic.com/v1/messages", headers, body

    if provider == "openai":
        body = {"model": model, "instructions": system, "input": [{"role": "user", "content": content}] if image else content, "store": False}
        if schema:
            body["text"] = {"format": {"type": "json_schema", "name": "plan", "strict": True, "schema": schema}}
        return "https://api.openai.com/v1/responses", headers, body

    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
    }
    if schema:
        body["response_format"] = {"type": "json_object"}
    if provider == "deepseek":
        return "https://api.deepseek.com/chat/completions", headers, body
    body["max_tokens"] = MAX_OUTPUT  # OpenRouter reserves credit for the maximum
    return f"{settings.base_url}/chat/completions", headers, body


def _parse(provider: str, data: dict) -> Answer:
    if provider == "gemini":
        status = data.get("status")
        if status not in (None, "completed"):
            raise AIError(f"Gemini stopped early ({status})")
        text, sources, searched = "", [], False
        for step in data.get("steps", []):
            searched = searched or step.get("type") == "google_search_call"
            if step.get("type") != "model_output":
                continue
            for block in step.get("content", []):
                if block.get("type") == "text":
                    text += block.get("text", "")
                    for note in block.get("annotations") or []:
                        if note.get("type") == "url_citation":
                            # Grounding links may be redirects; then the title holds the real domain.
                            title = str(note.get("title") or "")
                            is_domain = "." in title and " " not in title
                            sources.append(title if is_domain else domain_of(str(note.get("url") or "")))
        return Answer(text, list(dict.fromkeys(s.removeprefix("www.") for s in sources if s)), searched)

    if provider == "claude":
        if data.get("stop_reason") in ("max_tokens", "refusal"):
            raise AIError(f"Claude stopped early ({data['stop_reason']})")
        return Answer("".join(b.get("text", "") for b in data["content"] if b.get("type") == "text"))

    if provider == "openai":
        if data.get("status") not in (None, "completed"):
            raise AIError(f"OpenAI stopped early ({data.get('status')})")
        blocks = [b for item in data["output"] if item.get("type") == "message" for b in item["content"]]
        return Answer("".join(b.get("text", "") for b in blocks if b.get("type") == "output_text"))

    choice = data["choices"][0]
    if choice.get("finish_reason") == "length":
        raise AIError("The model ran out of output space")
    return Answer(choice["message"].get("content") or "")


def _explain(error: net.HttpError, settings: Settings) -> AIError:
    """Turn an HTTP error into a short message that never contains the key."""
    try:
        detail = json.loads(error.body)
        detail = detail[0] if isinstance(detail, list) and detail else detail
        detail = detail.get("error", detail)
        message = str(detail.get("message", "")) if isinstance(detail, dict) else str(detail)
    except (ValueError, AttributeError):
        message = ""
    message = settings.redact(message)[:200]
    if error.status in (401, 403) or "API_KEY_INVALID" in error.body:
        return KeyProblem(f"API key rejected. {message}".strip())
    if error.status == 402:
        return KeyProblem(f"The account has no credit left. {message}".strip())
    if error.status == 404:
        return AIError(f"Model or endpoint not found. {message}".strip())
    if error.status == 429:
        problem = Unavailable(f"Rate limit or quota reached (HTTP 429). Try again later. {message}".strip())
        # Gemini names the time of a daily limit only in its text: "Please retry in 16h4m33s".
        named = re.search(r"retry in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", message)
        parts = [float((part or "0").rstrip(".") or 0) for part in named.groups()] if named else [0, 0, 0]
        problem.wait = min(86400.0, max(error.retry_after or 0, parts[0] * 3600 + parts[1] * 60 + parts[2]))
        return problem
    if error.status in (408, 409) or error.status >= 500:
        return Unavailable(f"Provider is busy (HTTP {error.status}). {message}".strip())
    return AIError(f"Request refused (HTTP {error.status}). {message}".strip())


async def complete(
    settings: Settings, system: str, prompt: str, *, schema: dict | None = None, search: bool = False, retries: int = 2,
    image: bytes | None = None,
) -> Answer:
    if not settings.ready():
        raise KeyProblem("No API key saved for this provider")
    provider = settings.provider
    quick = _PICTURE_MODELS.get(provider, ()) if image and not settings.models.get(provider) else ()
    model = quick[0] if quick else await _pick_model(settings)
    attempt = 0
    while True:
        url, headers, body = _request(settings, model, system, prompt, schema, search, image)
        try:
            data = await net.request_json("POST", url, headers=headers, json_body=body, timeout=PICTURE_TIMEOUT if image else TIMEOUT)
            answer = _parse(provider, data)
        except net.NetworkError as error:
            problem: AIError = Unavailable(f"Network problem: {settings.redact(str(error))[:200]}")
            wait = 2.0 * 3**attempt
        except net.HttpError as error:
            problem = _explain(error, settings)
            if search and error.status == 429:
                raise SearchUnavailable(str(problem)) from None
            wait = error.retry_after if error.retry_after is not None else 2.0 * 3**attempt
            if error.status in (400, 422) and schema and not isinstance(problem, KeyProblem):
                # Older models and custom servers may lack JSON mode. The answer is validated anyway.
                schema = None
                continue
            if error.status in (403, 404) and not quick and not settings.models.get(provider) and model != DEFAULT_MODELS[provider]:
                # Listed, but this account cannot use it yet.
                model = DEFAULT_MODELS[provider]
                _newest[provider] = (model, time.time())
                continue
        except (KeyError, IndexError, TypeError, AttributeError):
            raise AIError("The provider sent an unexpected answer") from None
        else:
            if not answer.text.strip():
                raise AIError("The model returned an empty answer")
            answer.model = model
            return answer
        if quick and not isinstance(problem, KeyProblem) and attempt < PICTURE_RETRIES and (wait <= 30 or not attempt):
            attempt += 1
            model = quick[attempt % len(quick)]
            await asyncio.sleep(1 if attempt % len(quick) else wait)
            continue
        if not isinstance(problem, Unavailable) or attempt >= retries or wait > 30:
            raise problem
        attempt += 1
        await asyncio.sleep(wait)


async def test(settings: Settings) -> str:
    """Prove that key, endpoint, model and search work. Returns a message for the user."""
    request = "You are a connection test.", "Reply with the single word OK."
    message = f"The key works. Connected to {(await complete(settings, *request, retries=0)).model}."
    if settings.google_search():
        try:
            await complete(settings, *request, search=True, retries=0)
        except SearchUnavailable:
            message += " Google Search needs a paid Gemini plan, so free game guides are used instead."
        except AIError:
            pass  # the key itself is proven, and a busy search is handled per game
    return message
