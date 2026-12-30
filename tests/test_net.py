"""Real HTTP against a local server: headers, redirects, errors and limits."""
import asyncio
import importlib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from autoopt import net


@pytest.fixture
def server(monkeypatch):
    importlib.reload(net)  # undo the network block for this file
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/stolen")
            elif self.path == "/busy":
                self.send_response(429)
                self.send_header("Retry-After", "7")
            else:
                self.send_response(200)
            self.end_headers()
            if self.path == "/big":
                self.wfile.write(b"x" * 100)
            elif self.path != "/redirect":
                self.wfile.write(b'{"ok": true}')

        def log_message(self, *_):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()
    httpd.server_close()


def test_json_and_redirect_protection(server):
    url, seen = server
    assert asyncio.run(net.request_json("GET", url + "/a", params={"q": "x y"})) == {"ok": True}
    assert seen[0][0] == "/a?q=x+y"
    with pytest.raises(net.HttpError) as caught:
        asyncio.run(net.request("GET", url + "/redirect", headers={"Authorization": "Bearer k"}))
    assert caught.value.status == 302
    assert all(path != "/stolen" for path, _ in seen)


def test_errors(server, monkeypatch):
    url, _ = server
    with pytest.raises(net.HttpError) as caught:
        asyncio.run(net.request("GET", url + "/busy"))
    assert caught.value.retry_after == 7
    monkeypatch.setattr(net, "MAX_BYTES", 10)
    with pytest.raises(net.NetworkError, match="too large"):
        asyncio.run(net.request("GET", url + "/big"))
    with pytest.raises(net.NetworkError):
        asyncio.run(net.request("GET", "http://127.0.0.1:1/"))
