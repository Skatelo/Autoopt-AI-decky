"""Enter the API keys on a phone: a small web page, served by the Deck itself on the local network.

The page exists only while the QR window is open, for at most ten minutes, and only under a random
one-time path. It closes after a success or too many wrong paths. It is plain HTTP, because no
browser accepts a certificate for a private address, so the README asks for a trusted network.

A busy AI provider can take minutes to answer, and phones drop long requests. So the keys are saved
at once, and the phone then asks for the test result every two seconds.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import secrets
import socket
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path

PORT = 8770  # SteamOS lets the local network reach ports from 1024 up
OPEN_SECONDS = 600
LINGER_SECONDS = 60  # after a success, for a phone that has not fetched the result yet
READ_SECONDS = 15
MAX_BODY = 8192
MAX_WRONG = 20
MAX_CONNECTIONS = 16
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # without characters that look alike
_SIOCGIFADDR = 0x8915

_HEADERS = (
    "Cache-Control: no-store\r\n"
    "Referrer-Policy: no-referrer\r\n"
    "X-Content-Type-Options: nosniff\r\n"
    "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\r\n"
    "Connection: close\r\n"
)
_REASONS = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed", 413: "Content Too Large"}
_GONE = 404, "text/plain", b"This link is not valid any more. Open a new one on your Steam device."


def lan_address(cards: Path = Path("/sys/class/net")) -> str:
    """This device's IPv4 address on the local network, or "". A VPN's address would not work for a phone."""
    real = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        for card in sorted(cards.iterdir()) if cards.is_dir() else ():
            if not (card / "device").exists():
                continue  # virtual: VPN, bridge, loopback
            try:
                answer = fcntl.ioctl(probe.fileno(), _SIOCGIFADDR, struct.pack("256s", card.name.encode()[:15]))
                real.append(socket.inet_ntoa(answer[20:24]))
            except OSError:
                continue  # not connected
        try:
            probe.connect(("192.0.2.1", 9))  # sends nothing, only picks the outgoing address
            routed = probe.getsockname()[0]
        except OSError:
            routed = ""
    return routed if routed in real or not real else real[0]


class PhonePage:
    """``info()`` fills the page, ``save(fields)`` and ``test()`` return results, ``report(state, message)`` tells the UI."""

    def __init__(
        self,
        info: Callable[[], dict],
        save: Callable[[dict], Awaitable[dict]],
        test: Callable[[], Awaitable[dict]],
        report: Callable[[str, str], Awaitable[None]],
    ):
        self._info, self._save, self._test, self._report = info, save, test, report
        self._server: asyncio.Server | None = None
        self._timer: asyncio.Task | None = None
        self._testing: asyncio.Task | None = None
        self._status = {"state": "waiting", "message": ""}
        self._path = ""
        self._wrong = 0
        self._turn = 0  # changes with every start and stop, so that a slow start can tell it is outdated
        self._connections = 0

    async def start(self) -> str:
        """Open the page and return its link. Raises OSError without a network."""
        self.stop()
        turn = self._turn
        address = await asyncio.to_thread(lan_address)
        if not address:
            raise OSError("This device is not connected to a network")
        try:
            server = await asyncio.start_server(self._serve, address, PORT, limit=MAX_BODY)
        except OSError:  # port in use
            server = await asyncio.start_server(self._serve, address, 0, limit=MAX_BODY)
        if self._turn != turn:
            server.close()
            raise OSError("The window was closed")
        self._server, self._wrong = server, 0
        self._status = {"state": "waiting", "message": ""}
        self._path = "/" + "".join(secrets.choice(ALPHABET) for _ in range(6))
        self._close_in(OPEN_SECONDS, "The link expired after 10 minutes.")
        return f"http://{address}:{server.sockets[0].getsockname()[1]}{self._path}"

    def stop(self, url: str = "") -> None:
        """Close the page, or with ``url`` only if that is still the open link."""
        if url and not (self._path and url.endswith(self._path)):
            return
        self._turn += 1
        if self._server:
            self._server.close()
            self._server = None
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._path = ""

    def _close_in(self, seconds: float, message: str = "") -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = asyncio.create_task(self._close_after(seconds, message))

    async def _close_after(self, seconds: float, message: str = "") -> None:
        await asyncio.sleep(seconds)
        self._timer = None
        self.stop()
        if message:
            await self._report("closed", message)

    async def _tell(self, state: str, message: str = "") -> dict:
        self._status = {"state": state, "message": message}
        await self._report(state, message)
        return self._status

    async def _run_test(self, opened: str) -> None:
        try:
            result = await self._test()
        except Exception as error:  # the message could contain a key, the type cannot
            result = {"ok": False, "message": f"Unexpected error ({type(error).__name__})"}
        if self._path != opened:
            return  # the window was closed
        if result["ok"]:
            self._close_in(LINGER_SECONDS)
            await self._tell("done", result["message"])
        else:
            await self._tell("failed", f"Saved, but the test failed: {result['message']}")

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._connections >= MAX_CONNECTIONS:
            return writer.close()
        self._connections += 1
        try:
            status, kind, body = await self._answer(reader)
            writer.write(
                f"HTTP/1.1 {status} {_REASONS[status]}\r\nContent-Type: {kind}; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n{_HEADERS}\r\n".encode() + body
            )
            await asyncio.wait_for(writer.drain(), READ_SECONDS)
        except (OSError, EOFError, ValueError, asyncio.LimitOverrunError, asyncio.TimeoutError, RecursionError):
            pass  # a broken request or a phone that went away
        finally:
            self._connections -= 1
            writer.close()

    async def _answer(self, reader: asyncio.StreamReader) -> tuple[int, str, bytes]:
        async with asyncio.timeout(READ_SECONDS):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            request, *lines = head.split("\r\n")
            method, target, _ = request.split(" ", 2)
            headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in lines)}
            path = target.partition("?")[0].rstrip("/").lower()
            page = path.removesuffix("/status")
            opened = self._path
            if not opened or not secrets.compare_digest(page.encode("latin-1"), opened.encode()):
                await self._count_wrong(path)
                return _GONE
            if method == "GET" and page != path:
                if self._status["state"] == "done":
                    self.stop()  # the phone has its result
                return 200, "application/json", json.dumps(self._status).encode()
            if method == "GET":
                state = json.dumps(self._info()).replace("<", "\\u003c")
                return 200, "text/html", PAGE.replace("/*STATE*/null", state).encode()
            if method != "POST":
                return 405, "text/plain", b""
            length = int(headers.get("content-length", "0"))
            if not 0 < length <= MAX_BODY:
                return 413, "text/plain", b""
            fields = json.loads(await reader.readexactly(length))
        if not isinstance(fields, dict):
            return 400, "text/plain", b""
        if self._path != opened:
            return _GONE  # the window was closed while the request came in
        try:
            saved = await self._save(fields)
        except Exception as error:
            saved = {"ok": False, "message": f"Could not save the keys ({type(error).__name__})"}
        if self._path != opened:
            return _GONE
        if saved["ok"]:
            if self._testing:
                self._testing.cancel()  # these keys replace the ones being tested
            if self._status["state"] == "done":  # sent again before the page closed
                self._close_in(OPEN_SECONDS, "The link expired after 10 minutes.")
            status = await self._tell("testing")
            self._testing = asyncio.create_task(self._run_test(opened))
        else:
            status = await self._tell("failed", saved["message"])
        return 200, "application/json", json.dumps(status).encode()

    async def _count_wrong(self, path: str) -> None:
        if not self._path or path.startswith(("/favicon", "/apple-touch-icon")):  # browsers ask for these
            return
        self._wrong += 1
        if self._wrong >= MAX_WRONG:
            self.stop()
            await self._report("closed", "Closed after too many wrong links.")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AutoOpt AI keys</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0 auto;max-width:480px;padding:24px 20px 48px;background:#171d25;color:#e6e9ee;font:16px/1.45 system-ui,sans-serif}
h1{margin:0 0 4px;font-size:22px}
p{margin:0 0 20px;color:#a9b2bd}
label{display:block;margin:18px 0 6px;font-weight:600}
input,select{width:100%;min-height:48px;padding:10px 12px;border:1px solid #4a5361;border-radius:8px;background:#232b36;color:inherit;font:16px system-ui,sans-serif}
.hint{margin-top:6px;font-size:14px;color:#a9b2bd}
a{color:#66c0f4}
button{width:100%;min-height:52px;margin-top:28px;border:0;border-radius:8px;background:#1a72c4;color:#fff;font:600 17px system-ui,sans-serif}
button:disabled{opacity:.6}
#result{margin-top:18px;overflow-wrap:anywhere;font-weight:600}
.ok{color:#6fd154}.bad{color:#ff8a8a}
</style></head><body>
<h1>AutoOpt AI</h1>
<p>Paste your keys here. They go straight to your Steam device over your own network.</p>
<form id="form" novalidate>
<label for="provider">AI provider</label>
<select id="provider"></select>
<label for="api_key">AI API key</label>
<input id="api_key" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
<div class="hint" id="ai_hint"></div>
<div id="endpoint">
<label for="base_url">Endpoint</label>
<input id="base_url" type="url" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
<div class="hint">OpenRouter, or any OpenAI-compatible URL ending in /v1</div>
</div>
<label for="search_provider">Web search (optional)</label>
<select id="search_provider"></select>
<label for="search_key">Search API key (optional)</label>
<input id="search_key" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
<div class="hint" id="search_hint"></div>
<button id="send">Save &amp; Test</button>
<div id="result" role="status" aria-live="polite"></div>
</form>
<script>
const state = /*STATE*/null;
const AI = {
  gemini: ["Gemini", "https://aistudio.google.com/apikey"],
  openai: ["OpenAI", "https://platform.openai.com/api-keys"],
  claude: ["Claude", "https://platform.claude.com/settings/keys"],
  deepseek: ["DeepSeek", "https://platform.deepseek.com/api_keys"],
  openrouter: ["OpenRouter / Custom", "https://openrouter.ai/settings/keys"],
};
const SEARCH = {
  tinyfish: ["TinyFish (free key)", "https://agent.tinyfish.ai/api-keys"],
  tavily: ["Tavily", "https://app.tavily.com"],
  brave: ["Brave Search", "https://api-dashboard.search.brave.com"],
};
const $ = (id) => document.getElementById(id);
const fill = (id, options, chosen) => {
  for (const [value, [name]] of Object.entries(options)) $(id).add(new Option(name, value));
  if (options[chosen]) $(id).value = chosen;
};
const hint = (id, [name, url], saved) => {
  const link = Object.assign(document.createElement("a"), {
    href: url, target: "_blank", rel: "noreferrer", textContent: "Get a key from " + name.replace(/ [(/].*/, ""),
  });
  $(id).replaceChildren(saved ? "A key is saved. Leave this empty to keep it. " : "", link);
};
const show = () => {
  const ai = $("provider").value, search = $("search_provider").value;
  $("endpoint").hidden = ai !== "openrouter";
  hint("ai_hint", AI[ai], state.saved.includes(ai));
  hint("search_hint", SEARCH[search], state.search_saved.includes(search));
};
fill("provider", AI, state.provider);
fill("search_provider", SEARCH, state.search_provider);
$("base_url").value = state.base_url;
$("provider").onchange = () => { $("api_key").value = ""; show(); };
$("search_provider").onchange = () => { $("search_key").value = ""; show(); };
show();
const page = location.pathname.replace(/\/+$/, "");
const ask = async (url, options) => {
  const answer = await fetch(url, options);
  if (!answer.ok) throw new Error();
  return answer.json();
};
const result = async () => {
  for (let missed = 0; missed < 4; ) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    try {
      const status = await ask(page + "/status");
      if (status.state !== "testing") return status;
      missed = 0;
    } catch { missed++; }
  }
  return { state: "lost", message: "Your keys are saved. Look at your Steam device for the test result." };
};
const say = (text, kind) => { $("result").textContent = text; $("result").className = kind; };
$("form").onsubmit = async (event) => {
  event.preventDefault();
  const fields = {};
  for (const id of ["provider", "api_key", "base_url", "search_provider", "search_key"]) fields[id] = $(id).value.trim();
  $("send").disabled = true;
  say("Saving…", "");
  try {
    let status = await ask(page, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(fields),
    });
    if (status.state === "testing") {
      say("Saved. Testing the keys now. A busy AI service can take a minute or two.", "");
      status = await result();
    }
    if (status.state === "done") return say(status.message + " All done, you can close this page.", "ok");
    say(status.message, "bad");
  } catch {
    say("No answer from your Steam device. Check that the QR window is still open there and that both are on the same Wi-Fi.", "bad");
  }
  $("send").disabled = false;
};
</script></body></html>
"""
