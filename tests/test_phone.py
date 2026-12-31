"""The phone page over real local connections, from the link to the saved key."""
import asyncio
import json
import logging
import urllib.parse

import decky
import pytest

from autoopt import ai_client, net, phone
from autoopt.engine import Engine
from main import Plugin

KEY = "AIza-secret-1234567890"
OK = {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "OK"}]}]}


@pytest.fixture
def rig(world, web, monkeypatch):
    seen = []

    async def emit(*event):
        seen.append(event)

    monkeypatch.setattr(ai_client, "_newest", {})
    monkeypatch.setattr(phone, "lan_address", lambda: "127.0.0.1")
    monkeypatch.setattr(phone, "PORT", 0)
    monkeypatch.setattr(decky, "emit", emit, raising=False)
    web.routes["interactions"] = OK
    plugin = Plugin()
    plugin.engine = Engine(home=world.home, decky_home=world.decky, settings_dir=world.settings, emit=emit,
                           log=logging.getLogger("decky"))
    plugin.engine.settings.web_search = False
    plugin.seen, plugin.web = seen, web
    return plugin


async def http(url, body=None, method=None, head=""):
    parts = urllib.parse.urlsplit(url)
    data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    method = method or ("GET" if body is None else "POST")
    writer.write(f"{method} {parts.path or '/'} HTTP/1.1\r\nHost: x\r\nContent-Length: {len(data)}\r\n{head}\r\n".encode() + data)
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    headers, _, content = answer.partition(b"\r\n\r\n")
    return int(headers.split()[1]), headers.decode(), content.decode()


async def send(url, fields):
    """What the page does: post, then ask for the result."""
    code, _, answer = await http(url, fields)
    assert code == 200
    status = json.loads(answer)
    while status["state"] == "testing":
        await asyncio.sleep(0.01)
        status = json.loads((await http(url + "/status"))[2])
    return status


async def closed(url):
    try:
        await http(url)
    except OSError:
        return True
    return False


def test_keys_typed_on_the_phone_are_saved_tested_and_the_page_closes(rig, caplog):
    caplog.set_level(logging.DEBUG)

    async def go():
        opened = await rig.phone_start()
        status, headers, page = await http(opened["url"])
        assert opened["ok"] and status == 200 and "no-store" in headers and "<form" in page
        answer = await send(opened["url"], {"provider": "gemini", "api_key": f" {KEY}\n"})
        assert answer["state"] == "done" and "The key works" in answer["message"]
        assert await closed(opened["url"])
        return opened["url"]

    url = asyncio.run(go())
    assert rig.engine.settings.api_keys == {"gemini": KEY}
    assert json.loads(rig.engine.settings.path.read_text())["api_keys"] == {"gemini": KEY}
    assert rig.engine.settings.path.stat().st_mode & 0o777 == 0o600
    assert [event[:2] for event in rig.seen] == [("autoopt_phone", "testing"), ("autoopt_phone", "done")]
    assert KEY not in str(rig.seen) + caplog.text and url.rsplit("/", 1)[1] not in caplog.text


def test_a_rejected_key_can_be_corrected_on_the_same_page(rig):
    async def go():
        url = (await rig.phone_start())["url"]
        rig.web.routes["interactions"] = net.HttpError(400, '{"error": {"details": "API_KEY_INVALID"}}')
        first = await send(url, {"provider": "gemini", "api_key": KEY})
        assert first["state"] == "failed" and "Saved, but the test failed: API key rejected" in first["message"]
        assert rig.seen[-1] == ("autoopt_phone", "failed", first["message"])
        rig.web.routes["interactions"] = OK
        assert (await send(url, {"provider": "gemini", "api_key": KEY + "x"}))["state"] == "done"

    asyncio.run(go())
    assert rig.engine.settings.api_keys["gemini"] == KEY + "x"


def test_a_slow_test_never_keeps_the_phone_waiting(rig, monkeypatch):
    async def go():
        release, calls = asyncio.Event(), []

        async def slow(_settings):
            calls.append(1)
            await release.wait()
            return "The key works."

        monkeypatch.setattr(ai_client, "test", slow)
        url = (await rig.phone_start())["url"]
        for key in (KEY, KEY + "x"):  # sent again with a correction while the first test still runs
            assert json.loads((await http(url, {"provider": "gemini", "api_key": key}))[2])["state"] == "testing"
            assert rig.engine.settings.api_keys["gemini"] == key
        assert json.loads((await http(url + "/status"))[2])["state"] == "testing"
        release.set()
        await asyncio.sleep(0.05)
        assert json.loads((await http(url + "/status"))[2]) == {"state": "done", "message": "The key works."}
        assert await closed(url)
        assert [event[1] for event in rig.seen] == ["testing", "testing", "done"] and len(calls) == 2

    asyncio.run(go())


def test_closing_the_window_during_the_test_keeps_the_key(rig, monkeypatch):
    async def go():
        async def slow(_settings):
            await asyncio.sleep(0.05)
            return "The key works."

        monkeypatch.setattr(ai_client, "test", slow)
        await http((await rig.phone_start())["url"], {"provider": "gemini", "api_key": KEY})
        await rig.phone_stop()
        again = (await rig.phone_start())["url"]
        await asyncio.sleep(0.1)
        assert json.loads((await http(again + "/status"))[2])["state"] == "waiting"  # not the old result

    asyncio.run(go())
    assert rig.engine.settings.api_keys["gemini"] == KEY and [event[1] for event in rig.seen] == ["testing"]


def test_the_page_closes_even_if_the_phone_never_asks_again(rig, monkeypatch):
    monkeypatch.setattr(phone, "LINGER_SECONDS", 0.05)

    async def go():
        url = (await rig.phone_start())["url"]
        await http(url, {"provider": "gemini", "api_key": KEY})
        await asyncio.sleep(0.3)
        assert await closed(url)

    asyncio.run(go())
    assert rig.seen[-1][1] == "done"  # and no "closed" on top of it


def test_the_page_never_shows_a_saved_key(rig):
    rig.engine.settings.update({"provider": "gemini", "api_key": KEY, "search_provider": "tavily", "search_key": "tvly-secret-123456"})

    async def go():
        return (await http((await rig.phone_start())["url"]))[2]

    page = asyncio.run(go())
    assert '"saved": ["gemini"]' in page and '"search_saved": ["tavily"]' in page
    assert KEY[-4:] not in page and "123456" not in page


def test_only_what_was_filled_in_changes(rig):
    settings = rig.engine.settings
    settings.update({"provider": "gemini", "api_key": KEY, "model": "my-model", "search_provider": "duckduckgo"})

    async def go(fields):
        return (await send((await rig.phone_start())["url"], fields))["state"]

    base = {"provider": "gemini", "api_key": "", "base_url": "https://evil.example/v1", "search_provider": "tavily", "search_key": ""}
    assert asyncio.run(go(base)) == "done"
    assert (settings.models["gemini"], settings.search_provider, settings.api_keys["gemini"]) == ("my-model", "duckduckgo", KEY)
    assert settings.base_url == "https://openrouter.ai/api/v1"
    assert asyncio.run(go({**base, "search_provider": "tinyfish", "search_key": "tf-key"})) == "done"
    assert settings.search_provider == "tinyfish" and settings.search_keys == {"tinyfish": "tf-key"}


def test_a_provider_without_a_key_does_not_replace_a_working_one(rig):
    rig.engine.settings.update({"provider": "gemini", "api_key": KEY})

    async def go():
        return await send((await rig.phone_start())["url"], {"provider": "claude", "api_key": ""})

    answer = asyncio.run(go())
    assert answer["state"] == "failed" and answer["message"].startswith("No API key")
    assert rig.engine.settings.provider == "gemini" and rig.engine.settings.ready()


def test_guessing_the_link_closes_the_page(rig):
    async def go():
        url = (await rig.phone_start())["url"]
        root = url.rsplit("/", 1)[0]
        for _ in range(phone.MAX_WRONG + 5):  # what browsers ask for by themselves is not a guess
            assert (await http(f"{root}/favicon.ico"))[0] == 404
        for _ in range(phone.MAX_WRONG - 1):
            assert (await http(f"{root}/aaaaaa", {"provider": "gemini", "api_key": KEY}))[0] == 404
        assert (await http(url.upper().replace("HTTP", "http")))[0] == 200  # a link typed in capitals works
        assert (await http(f"{root}/"))[0] == 404
        assert await closed(url)

    asyncio.run(go())
    assert rig.engine.settings.api_keys == {} and rig.seen[-1][1] == "closed"


@pytest.mark.parametrize("body, method, head, status", [
    (b"not json", None, "", None), (b"[1]", None, "", 400), (b"x" * (phone.MAX_BODY + 1), None, "", 413),
    (None, "POST", "", 413), (None, "PUT", "", 405), (None, None, "A: " + "b" * 70000 + "\r\n", None),
])
def test_bad_requests_save_nothing_and_leave_the_page_open(rig, body, method, head, status):
    async def go():
        url = (await rig.phone_start())["url"]
        try:
            assert (await http(url, body, method, head))[0] == status
        except (OSError, IndexError):  # dropped without an answer
            assert status is None
        assert (await http(url))[0] == 200

    asyncio.run(go())
    assert rig.engine.settings.api_keys == {} and not rig.seen


def test_closing_the_window_or_a_new_link_ends_the_old_one(rig):
    async def go():
        first = (await rig.phone_start())["url"]
        second = (await rig.phone_start())["url"]
        assert first != second and await closed(first) and (await http(second))[0] == 200
        await rig.phone_stop()
        assert await closed(second)
        third = (await rig.phone_start())["url"]
        await rig._unload()
        assert await closed(third)

    rig.engine._tasks = []
    asyncio.run(go())


def test_the_link_expires(rig, monkeypatch):
    monkeypatch.setattr(phone, "OPEN_SECONDS", 0.05)

    async def go():
        url = (await rig.phone_start())["url"]
        await asyncio.sleep(0.2)
        assert await closed(url)

    asyncio.run(go())
    assert rig.seen[-1][1] == "closed" and "expired" in rig.seen[-1][2]


def test_a_silent_connection_is_dropped(rig, monkeypatch):
    monkeypatch.setattr(phone, "READ_SECONDS", 0.05)

    async def go():
        parts = urllib.parse.urlsplit((await rig.phone_start())["url"])
        reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
        assert await asyncio.wait_for(reader.read(), 2) == b""
        writer.close()

    asyncio.run(go())


def test_a_failed_save_is_reported_without_the_key(rig, monkeypatch):
    def full(self):
        raise OSError(28, f"No space left for {KEY}")

    monkeypatch.setattr(type(rig.engine.settings), "save", full)

    async def go():
        return await send((await rig.phone_start())["url"], {"provider": "gemini", "api_key": KEY})

    assert asyncio.run(go()) == {"state": "failed", "message": "Could not save the keys (OSError)"}
    shown = rig.engine.settings.public()
    assert not shown["ready"] and shown["key_hints"] == {}  # the panel must not claim the key is saved


def test_no_network_is_explained(rig, monkeypatch):
    monkeypatch.setattr(phone, "lan_address", lambda: "")
    result = asyncio.run(rig.phone_start())
    assert not result["ok"] and "not connected to a network" in result["message"] and result["url"] == ""


def test_a_used_port_falls_back_to_a_free_one(rig, monkeypatch):
    async def go():
        busy = await asyncio.start_server(lambda *_: None, "127.0.0.1", 0)
        port = busy.sockets[0].getsockname()[1]
        monkeypatch.setattr(phone, "PORT", port)
        url = (await rig.phone_start())["url"]
        assert urllib.parse.urlsplit(url).port != port and (await http(url))[0] == 200
        await rig.phone_stop()
        busy.close()

    asyncio.run(go())


@pytest.mark.parametrize("cards, routed, expected", [
    ({"wlan0": "192.168.1.20"}, "192.168.1.20", "192.168.1.20"),
    ({"wlan0": "192.168.1.20", "tun0": None}, "10.8.0.2", "192.168.1.20"),  # a VPN owns the route
    ({"eth0": "192.168.1.9", "wlan0": "192.168.1.20"}, "192.168.1.20", "192.168.1.20"),
    ({"wlan0": "192.168.1.20"}, "", "192.168.1.20"),  # local network without internet
    ({"wlan0": ""}, "", ""),
    ({}, "192.168.1.30", "192.168.1.30"),
])
def test_address_is_the_one_a_phone_can_reach(tmp_path, monkeypatch, cards, routed, expected):
    for name, address in cards.items():
        (tmp_path / name).mkdir()
        if address is not None:  # None: virtual, such as a VPN
            (tmp_path / name / "device").mkdir()

    def ioctl(_fd, _request, name):
        address = cards[name.rstrip(b"\0").decode()]
        if not address:
            raise OSError("no address")
        return bytes(20) + phone.socket.inet_aton(address) + bytes(232)

    class Probe:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def fileno(self): return 0
        def getsockname(self): return routed, 0
        def connect(self, _):
            if not routed:
                raise OSError("unreachable")

    monkeypatch.setattr(phone.fcntl, "ioctl", ioctl)
    monkeypatch.setattr(phone.socket, "socket", lambda *_: Probe())
    assert phone.lan_address(tmp_path) == expected


def test_a_request_from_a_closed_window_cannot_touch_the_next_one(rig):
    async def go():
        first = urllib.parse.urlsplit((await rig.phone_start())["url"])
        body = json.dumps({"provider": "gemini", "api_key": KEY}).encode()
        reader, writer = await asyncio.open_connection(first.hostname, first.port)
        writer.write(f"POST {first.path} HTTP/1.1\r\nContent-Length: {len(body)}\r\n\r\n".encode())
        await asyncio.sleep(0.05)
        second = (await rig.phone_start())["url"]
        writer.write(body)
        assert b" 404 " in await asyncio.wait_for(reader.read(), 2)
        writer.close()
        assert (await http(second))[0] == 200

    asyncio.run(go())
    assert rig.engine.settings.api_keys == {} and not rig.seen


@pytest.mark.parametrize("then", ["reopen", "close", "unload"])
def test_a_slow_start_does_not_outlive_its_window(rig, monkeypatch, then):
    import threading
    release, calls = threading.Event(), []

    def address():
        calls.append(1)
        if len(calls) == 1:
            release.wait(5)
        return "127.0.0.1"

    monkeypatch.setattr(phone, "lan_address", address)

    async def go():
        slow = asyncio.create_task(rig.phone_start())
        while not calls:
            await asyncio.sleep(0.01)
        second = ""
        if then == "reopen":
            second = (await rig.phone_start())["url"]
        elif then == "close":
            await rig.phone_stop()
        else:
            rig.engine._tasks = []
            await rig._unload()
        release.set()
        result = await slow
        assert not result["ok"] and result["url"] == ""
        assert (rig.phone._server is not None) == (then == "reopen")
        if second:
            assert (await http(second))[0] == 200

    asyncio.run(go())


def test_a_late_stop_only_closes_its_own_link(rig):
    async def go():
        first = (await rig.phone_start())["url"]
        second = (await rig.phone_start())["url"]
        await rig.phone_stop(first)
        assert (await http(second))[0] == 200
        await rig.phone_stop(second)
        assert await closed(second)

    asyncio.run(go())


def test_too_many_connections_are_refused_and_recover(rig):
    async def go():
        url = (await rig.phone_start())["url"]
        parts = urllib.parse.urlsplit(url)
        held = [await asyncio.open_connection(parts.hostname, parts.port) for _ in range(phone.MAX_CONNECTIONS)]
        await asyncio.sleep(0.05)
        reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
        assert await asyncio.wait_for(reader.read(), 2) == b""
        for _, each in [*held, (reader, writer)]:
            each.close()
        await asyncio.sleep(0.05)
        assert (await http(url))[0] == 200

    asyncio.run(go())


def test_deeply_nested_json_is_dropped_quietly(rig, monkeypatch, caplog):
    def deep(_text):
        raise RecursionError  # Python 3.11 does this for a few thousand brackets

    async def go():
        url = (await rig.phone_start())["url"]
        with monkeypatch.context() as patch:
            patch.setattr(phone.json, "loads", deep)
            with pytest.raises((OSError, IndexError)):
                await http(url, b"[]")
        assert (await http(url))[0] == 200

    asyncio.run(go())
    assert "Unhandled" not in caplog.text


def test_an_invalid_correction_does_not_cancel_the_running_test(rig, monkeypatch):
    async def go():
        release = asyncio.Event()

        async def slow(_settings):
            await release.wait()
            return "The key works."

        monkeypatch.setattr(ai_client, "test", slow)
        url = (await rig.phone_start())["url"]
        await http(url, {"provider": "gemini", "api_key": KEY})
        wrong = json.loads((await http(url, {"provider": "claude", "api_key": ""}))[2])
        assert wrong["state"] == "failed"
        release.set()
        await asyncio.sleep(0.05)
        assert json.loads((await http(url + "/status"))[2])["state"] == "done"

    asyncio.run(go())


def test_sending_again_after_a_success_keeps_the_page_open_for_the_new_test(rig, monkeypatch):
    monkeypatch.setattr(phone, "LINGER_SECONDS", 0.1)

    async def go():
        async def slow(_settings):
            await asyncio.sleep(0.3 if rig.engine.settings.api_keys["gemini"] != KEY else 0)
            return "The key works."

        monkeypatch.setattr(ai_client, "test", slow)
        url = (await rig.phone_start())["url"]
        await http(url, {"provider": "gemini", "api_key": KEY})
        await asyncio.sleep(0.03)
        assert (await send(url, {"provider": "gemini", "api_key": KEY + "x"}))["state"] == "done"

    asyncio.run(go())
