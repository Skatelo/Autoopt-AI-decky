"""Small async HTTP client on the standard library.

Decky runs plugins inside a frozen interpreter, so only modules bundled with
Decky Loader may be imported (see tests/test_packaging.py).
"""
from __future__ import annotations

import asyncio
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 8 * 1024 * 1024
_context: ssl.SSLContext | None = None


class NetworkError(Exception):
    """The request never produced an HTTP response."""


class HttpError(Exception):
    def __init__(self, status: int, body: str, retry_after: float | None = None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body
        self.retry_after = retry_after


def _ssl_context() -> ssl.SSLContext:
    """The frozen interpreter has no usable default CA path, so find one."""
    global _context
    if _context is None:
        cafile = None
        try:
            import certifi

            cafile = certifi.where()
        except ImportError:
            pass
        for path in (cafile, "/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
            if path and os.path.exists(path):
                _context = ssl.create_default_context(cafile=path)
                break
        else:
            _context = ssl.create_default_context()
    return _context


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib re-sends auth headers to redirect targets, which would leak API keys."""

    def redirect_request(self, *args, **kwargs):
        return None


def _send(method: str, url: str, headers: dict, data: bytes | None, timeout: float) -> str:
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=_ssl_context())
    )
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_BYTES + 1)
            status = response.status
    except urllib.error.HTTPError as error:
        body = error.read(64 * 1024).decode("utf-8", "replace")
        try:
            retry_after = float(error.headers.get("Retry-After", ""))
        except ValueError:
            retry_after = None
        raise HttpError(error.code, body, retry_after) from None
    except Exception as error:  # URLError, TimeoutError, ssl and http.client errors
        raise NetworkError(str(getattr(error, "reason", None) or error)) from None
    if len(raw) > MAX_BYTES:
        raise NetworkError("response too large")
    text = raw.decode("utf-8", "replace")
    if status != 200:
        raise HttpError(status, text)
    return text


async def request(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    json_body: object = None,
    form: dict | None = None,
    timeout: float = 30,
) -> str:
    """Send a request from a worker thread. Anything but HTTP 200 raises."""
    all_headers = {"User-Agent": "AutoOptAI/1.0 (Decky plugin)", "Accept": "*/*", **(headers or {})}
    data = None
    if params:
        url += "?" + urllib.parse.urlencode(params)
    if json_body is not None:
        data = json.dumps(json_body).encode()
        all_headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        all_headers["Content-Type"] = "application/x-www-form-urlencoded"
    return await asyncio.to_thread(_send, method, url, all_headers, data, timeout)


async def request_json(method: str, url: str, **kwargs):
    text = await request(method, url, **kwargs)
    try:
        return json.loads(text)
    except ValueError:
        raise NetworkError("server returned invalid JSON") from None
