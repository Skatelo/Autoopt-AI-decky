"""The AI in a game's own menu: the X and gamescope client, the rules for input, and the button in the plugin."""
import asyncio
import json
import os
import struct

import pytest
from conftest import APPID
from test_any_game import TIP, advice, rig, run  # noqa: F401
from test_engine import gemini

from autoopt import ai_client, detector, menu, net, screen
from autoopt.store import Settings

PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 1280, 800)


# ---------------------------------------------------------------- screen
class Server:
    """An X server and a gamescope, just enough for one game window of 640x400 on a 1280x800 screen."""

    def __init__(self, folder, focused=APPID):
        self.folder, self.focused, self.input, self.atoms = folder, focused, [], []
        (folder / "x").mkdir()

    async def __aenter__(self):
        self.servers = [
            await asyncio.start_unix_server(self.x, self.folder / "x/X7"),
            await asyncio.start_unix_server(self.wayland, self.folder / "gamescope-0"),
        ]
        return self

    async def __aexit__(self, *_):
        for server in self.servers:
            server.close()

    def values(self, name):
        focus = [int(self.focused)] if self.focused else []
        display = struct.unpack("=I", b":7\0\0")
        return {"GAMESCOPE_FOCUSED_APP": focus, "GAMESCOPE_FOCUSED_WINDOW": [55], "GAMESCOPE_FOCUS_DISPLAY": display}[name]

    async def x(self, reader, writer):
        await reader.readexactly(12)
        setup = bytearray(32 + 8 + 8 + 40)  # vendor of 5 bytes, one format, one screen
        struct.pack_into("=H", setup, 16, 5)
        setup[21] = 1
        struct.pack_into("=I", setup, 48, 99)
        writer.write(struct.pack("=BBHHH", 1, 0, 11, 0, len(setup) // 4) + setup)
        sequence = 0
        try:
            while True:
                opcode, _, length = struct.unpack("=BBH", await reader.readexactly(4))
                body = await reader.readexactly(length * 4 - 4)
                sequence += 1
                extra, fields, detail = b"", b"", 0
                if opcode == 16:
                    self.atoms.append(body[4:4 + struct.unpack_from("=H", body)[0]].decode())
                    fields = struct.pack("=I", len(self.atoms))
                elif opcode == 20:
                    window, atom = struct.unpack_from("=II", body)
                    assert window == 99
                    numbers = self.values(self.atoms[atom - 1])
                    detail, extra = 32, struct.pack(f"={len(numbers)}I", *numbers)
                    fields = struct.pack("=III", 6, 0, len(numbers))
                elif opcode == 14:
                    fields = struct.pack("=IhhHH", 99, 0, 0, 640, 400)
                elif opcode == 98:
                    fields = bytes([1, 140])
                elif opcode == 140:
                    kind, code, x, y = struct.unpack_from("=BB18xhh", body)
                    self.input.append((kind, code, x, y) if kind == 6 else (kind, code))
                    continue
                writer.write(struct.pack("=BBHI", 1, detail, sequence, len(extra) // 4) + fields.ljust(24, b"\0") + extra)
        except (EOFError, ConnectionError):
            pass

    async def wayland(self, reader, writer):
        def event(target, opcode, body=b""):
            writer.write(struct.pack("=II", target, (8 + len(body)) << 16 | opcode) + body)

        try:
            while True:
                target, size = struct.unpack("=II", await reader.readexactly(8))
                body = await reader.readexactly((size >> 16) - 8)
                if (target, size & 0xFFFF) == (1, 1):
                    event(2, 0, struct.pack("=II", 9, 18) + b"gamescope_control\0\0\0" + struct.pack("=I", 7))
                elif (target, size & 0xFFFF) == (1, 0):
                    event(3, 0, struct.pack("=I", 0))
                elif (target, size & 0xFFFF) == (4, 2):
                    path = body[4:4 + struct.unpack_from("=I", body)[0] - 1].decode()
                    assert struct.unpack("=II", body[-8:]) == (1, 0)  # the game only, not the Steam interface
                    with open(path, "wb") as file:
                        file.write(PNG)
                    event(4, 2, body[:-8])
        except (EOFError, ConnectionError):
            pass


@pytest.fixture
def folder(tmp_path):  # socket paths are limited to 108 bytes
    link = f"/tmp/aomenu{os.getpid()}"
    os.symlink(tmp_path, link)
    yield type(tmp_path)(link)
    os.unlink(link)


def use(folder, action, **options):
    async def go():
        async with Server(folder, **options) as server:
            async with screen.Screen(APPID, folder, folder / "x") as view:
                await action(view, server)
            assert not (folder / "autoopt-screen.png").exists()
            return server.input

    return asyncio.run(go())


def test_picture_keys_and_clicks_reach_the_game(folder):
    async def action(view, _):
        assert await view.picture() == PNG
        await view.press("enter")
        await view.press("scroll_down")
        await view.click(0.5, 0.25)

    assert use(folder, action) == [(2, 36), (3, 36), (4, 5), (5, 5), (6, 0, 320, 100), (4, 1), (5, 1)]


def test_nothing_is_pressed_while_the_steam_menu_is_open(folder):
    async def action(view, server):
        await view.picture()
        server.focused = "769"
        for attempt in (view.press("enter"), view.click(0.5, 0.5), view.picture()):
            with pytest.raises(screen.NotInFront):
                await attempt

    assert use(folder, action) == []


def test_a_key_is_released_when_the_player_stops(folder):
    async def action(view, server):
        task = asyncio.create_task(view.press("down"))
        while not server.input:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert use(folder, action) == [(2, 116), (3, 116)]


def test_says_when_there_is_no_game_mode(folder):
    async def go():
        async with screen.Screen(APPID, folder, folder / "none"):
            pass

    with pytest.raises(screen.Unavailable, match="Game Mode"):
        asyncio.run(go())


@pytest.mark.parametrize("size, point, clicked", [
    ((1280, 800), (0.5, 0.5), (320, 200)),
    ((1280, 1000), (0.5, 0.1), (320, 0)),  # black bars of 100 lines above and below
    ((1280, 1000), (0.5, 0.05), None),  # on the black bar
    ((1600, 800), (0.1, 0.5), (0, 200)),  # bars on the left and right
])
def test_clicks_allow_for_black_bars(folder, size, point, clicked):
    async def action(view, _):
        view._shown = size
        await view.click(*point)

    assert use(folder, action) == ([(6, 0, *clicked), (4, 1), (5, 1)] if clicked else [])


# ---------------------------------------------------------------- menu
class Game:
    """A menu with an apply button. Leaving without it loses the changes."""

    def __init__(self, keeps=True):
        self.keeps, self.page, self.row = keeps, "main", 0
        self.shown, self.saved, self.used = {"Shadows": 3, "V-Sync": 1}, {"Shadows": 3, "V-Sync": 1}, []

    @property
    def items(self):
        return {"main": ["Play", "Graphics", "Store"], "graphics": ["Shadows", "V-Sync", "Apply"]}[self.page]

    async def in_front(self):
        return True

    async def picture(self):
        return json.dumps([self.page, self.items[self.row], self.shown]).encode()

    async def press(self, key):
        item = self.items[self.row]
        if key in ("up", "down"):
            self.row = (self.row + (1 if key == "down" else -1)) % len(self.items)
        elif key in ("left", "right") and item in self.shown:
            self.shown[item] = max(0, self.shown[item] + (1 if key == "right" else -1))
        elif key == "enter":
            self.used.append(item)
            if item == "Graphics":
                self.page, self.row = "graphics", 0
            elif item == "Apply" and self.keeps:
                self.saved = dict(self.shown)
        elif key == "escape":
            self.page, self.row, self.shown = "main", 0, dict(self.saved)

    async def click(self, x, y):
        self.used.append((x, y))


def act(do, label="", times=1, x=0, y=0):
    return {"do": do, "label": label, "times": times, "x": x, "y": y}


GOALS = [{"key": "Shadows", "new": "1"}, {"key": "Fog", "new": "Low"}]


def play(monkeypatch, tmp_path, game, player, goals=GOALS):
    """``player`` gets (page, highlighted item, shown values, prompt) and returns (actions, state)."""
    monkeypatch.setattr(menu, "SETTLE_SECONDS", 0)
    steps, reports = [], []

    async def answer(settings, system, prompt, *, schema, image, **_):
        page, item, shown = json.loads(image)
        actions, state = player(page, item, shown, prompt)
        steps.append(state)
        assert state in schema["properties"]["state"]["enum"]
        seen = [{"number": 1, "name": "Shadows", "value": str(shown["Shadows"]), "ok": shown["Shadows"] == 1}] if page == "graphics" else []
        plan = {"screen": page, "highlighted": item, "settings": seen, "state": state, "actions": actions}
        return ai_client.Answer(json.dumps(plan))

    async def report(text):
        reports.append(text)

    monkeypatch.setattr(ai_client, "complete", answer)
    attempt = menu.Run(goals)
    problem = asyncio.run(attempt.play(Settings(tmp_path), game, "Game", report))
    return attempt, problem, len(steps)


def good(page, item, shown, prompt):
    if page == "main":
        return [act("enter", "Graphics") if item == "Graphics" else act("down")], "working"
    if "leave the graphics settings" in prompt:
        return [act("enter", "Apply") if item == "Apply" else act("down")], "working"
    if shown["Shadows"] > 1:
        return [act("left", "Shadows", shown["Shadows"] - 1)], "working"
    return [], "done"


def test_settings_are_applied_and_checked_after_reopening_the_page(monkeypatch, tmp_path):
    game = Game()
    attempt, problem, _ = play(monkeypatch, tmp_path, game, good)
    assert problem == "" and attempt.confirmed
    assert game.saved == {"Shadows": 1, "V-Sync": 1} and game.used == ["Graphics", "Apply", "Graphics"]
    assert attempt.changes == [{"key": "Shadows", "old": "3", "new": "1"}] and attempt.left == ["Fog"]


def test_a_game_that_drops_the_values_is_not_a_success(monkeypatch, tmp_path):
    attempt, problem, _ = play(monkeypatch, tmp_path, Game(keeps=False), good)
    assert "did not keep" in problem and not attempt.confirmed and not attempt.changes


def test_done_is_not_believed_without_the_check(monkeypatch, tmp_path):
    def lazy(page, item, shown, prompt):
        actions, state = good(page, item, shown, prompt)
        return ([], "working") if "leave the graphics settings" in prompt else (actions, state)

    attempt, problem, _ = play(monkeypatch, tmp_path, Game(), lazy)
    assert problem == menu.UNCHECKED and not attempt.confirmed


@pytest.mark.parametrize("label", ["Store", "New Game", "Delete save", "Quit to Desktop", "Reset to defaults", "Multiplayer", "Buy", ""])
def test_dangerous_items_are_never_used(monkeypatch, tmp_path, label):
    game = Game()
    monkeypatch.setattr(Game, "items", property(lambda self: [label or "Play"]))
    monkeypatch.setattr(menu, "MAX_STEPS", 3)
    _, problem, steps = play(monkeypatch, tmp_path, game, lambda *_: ([act("enter", label)], "working"))
    _, _, _ = play(monkeypatch, tmp_path, game, lambda *_: ([act("click", label, x=500, y=500)], "working"))
    assert game.used == [] and steps == 3 and "3 steps" in problem


def test_the_name_on_the_screen_counts_not_only_the_name_the_ai_gives(monkeypatch, tmp_path):
    game = Game()
    monkeypatch.setattr(Game, "items", property(lambda self: ["New Game"]))
    monkeypatch.setattr(menu, "MAX_STEPS", 1)
    play(monkeypatch, tmp_path, game, lambda *_: ([act("enter", "New")], "working"))
    assert game.used == []


@pytest.mark.parametrize("actions, row, shown", [
    ([act("down"), act("enter", "V-Sync")], 1, 3),  # confirm without having seen what is highlighted
    ([act("down"), act("left", "Shadows")], 1, 3),  # would change V-Sync
    ([act("enter", "Apply")], 0, 3),  # not highlighted
    ([act("left", "V-Sync")], 0, 3),  # would change Shadows, which is highlighted
    ([act("right")], 0, 3),  # does not say what it changes
    ([act("left", "Shadows"), act("left", "Shadows")], 0, 1),  # the same key again is fine
    ([act("rm -rf"), act("down")], 0, 3),
    ([act("click", "Shadows", x=5000)], 0, 3),
    ([act("down", times=10_000)], 1, 3),  # ten at most, then it wraps to the second of three
])
def test_nothing_is_pressed_blindly(monkeypatch, tmp_path, actions, row, shown):
    game = Game()
    game.page = "graphics"
    monkeypatch.setattr(menu, "MAX_STEPS", 1)
    play(monkeypatch, tmp_path, game, lambda *_: (actions, "working"))
    assert (game.row, game.shown["Shadows"], game.shown["V-Sync"], game.used) == (row, shown, 1, [])


def test_already_right_and_stuck_end_the_run(monkeypatch, tmp_path):
    game = Game()
    game.page, game.shown = "graphics", {"Shadows": 1, "V-Sync": 1}
    attempt, problem, steps = play(monkeypatch, tmp_path, game, lambda *_: ([], "done"))
    assert (problem, steps, attempt.changes, attempt.left) == ("", 1, [], ["Fog"])
    attempt, problem, steps = play(monkeypatch, tmp_path, Game(), lambda *_: ([], "stuck"))
    assert steps == 1 and "could not operate" in problem and not attempt.confirmed


def test_a_setting_the_game_does_not_have_is_reported_as_not_set():
    attempt = menu.Run([{"key": "V-Sync", "new": "Off"}, {"key": "Fog", "new": "Off"}, {"key": "Bloom", "new": "Off"}])
    line = {"name": "V-Sync", "value": "Off", "ok": True}
    attempt._read({"settings": [{"number": 1, **line}, {"number": 2, **line}, {"number": 3, **line, "name": ""}, {"number": 9, **line}, 5]})
    assert attempt.left == ["Fog", "Bloom"] and attempt.now == {0: "Off"}


# ---------------------------------------------------------------- pictures for the AI
@pytest.mark.parametrize("provider, find", [
    ("gemini", lambda body: body["input"][1]["data"]),
    ("claude", lambda body: body["messages"][0]["content"][1]["source"]["data"]),
    ("openai", lambda body: body["input"][0]["content"][1]["image_url"]),
    ("openrouter", lambda body: body["messages"][1]["content"][1]["image_url"]["url"]),
])
def test_every_provider_gets_the_picture(tmp_path, provider, find):
    settings = Settings(tmp_path)
    settings.provider, settings.api_keys = provider, {provider: "k"}
    _, _, body = ai_client._request(settings, "m", "s", "p", None, False, b"png")
    assert find(body).endswith("cG5n") and "p" in json.dumps(body)


def ask_with_picture(web, tmp_path, monkeypatch, answers):
    async def no_wait(_):
        pass

    monkeypatch.setattr(ai_client.asyncio, "sleep", no_wait)
    web.routes["interactions"] = lambda _: answers.pop(0)
    settings = Settings(tmp_path)
    settings.api_keys = {"gemini": "k"}
    answer = asyncio.run(ai_client.complete(settings, "s", "p", image=b"png"))
    return answer.model, [call["json_body"]["model"] for call in web.calls]


def test_busy_picture_models_take_turns_and_spare_the_normal_model(web, tmp_path, monkeypatch):
    busy = net.HttpError(503, "")
    model, asked = ask_with_picture(web, tmp_path, monkeypatch, [busy, busy, busy, gemini([])])
    first, second = ai_client._PICTURE_MODELS["gemini"]
    assert asked == [first, second, first, second] and model == second


def test_used_up_picture_models_say_so(web, tmp_path, monkeypatch):
    used_up = net.HttpError(429, "", 60_000.0)
    with pytest.raises(ai_client.Unavailable, match="quota"):
        ask_with_picture(web, tmp_path, monkeypatch, [used_up] * 9)
    assert len(web.calls) == 2


# ---------------------------------------------------------------- the button
@pytest.fixture
def ready(rig, monkeypatch, tmp_path):  # noqa: F811
    """A game with advice that is running, a pretend menu instead of a screen, and an AI that plays it."""
    rig.web.routes["generativelanguage"] = advice([TIP])
    run(rig)
    rig.game = Game()

    class View(Game):
        def __init__(self, appid):
            assert appid == APPID

        async def __aenter__(self):
            return rig.game

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(screen, "Screen", View)
    monkeypatch.setattr(detector, "in_use", lambda *_: True)
    monkeypatch.setattr(menu, "SETTLE_SECONDS", 0)

    async def answer(settings, system, prompt, *, image, **_):
        page, item, shown = json.loads(image)
        actions, state = good(page, item, shown, prompt)
        seen = [{"number": 1, "name": "Shadows", "value": str(shown["Shadows"]), "ok": True}] if page == "graphics" else []
        return ai_client.Answer(json.dumps({"screen": page, "highlighted": item, "settings": seen, "state": state, "actions": actions}))

    monkeypatch.setattr(ai_client, "complete", answer)
    return rig


def press_button(rig, meanwhile=None):  # noqa: F811
    async def go():
        await rig.engine._refresh()
        result = await rig.engine.menu_start(APPID)
        if rig.engine._menu:
            task = rig.engine._menu[1]
            if meanwhile:
                await meanwhile()
            await asyncio.gather(task, return_exceptions=True)
        return result

    result = asyncio.run(go())
    return result, rig.engine.store.games[APPID]


def test_the_button_sets_the_recommended_settings(ready):
    result, record = press_button(ready)
    assert result["ok"] and ready.game.saved["Shadows"] == 1
    assert record["menu"] == {
        "running": False, "message": "1 setting changed.", "changes": [{"key": "Shadow Quality", "old": "3", "new": "1"}], "left": [],
    }
    assert record["status"] == "advice" and record["tuned"] and "1 setting changed" in ready.toasts[-1]


def test_stopping_is_honest_about_unchecked_changes(ready):
    async def stop_after_the_change():
        while ready.game.shown["Shadows"] == 3 or not ready.engine.store.games[APPID]["menu"]["changes"]:
            await asyncio.sleep(0)
        await ready.engine.menu_stop()

    _, record = press_button(ready, stop_after_the_change)
    assert not record["menu"]["running"] and "check in the game" in record["menu"]["message"] and "Stopped" in record["menu"]["message"]
    assert ready.engine._menu is None


def test_opening_the_steam_menu_stops_the_ai(ready, monkeypatch):
    press = ready.game.press

    async def press_until_the_change(key):
        if ready.game.shown["Shadows"] < 3:
            raise screen.NotInFront("The game is not in front")
        await press(key)

    monkeypatch.setattr(ready.game, "press", press_until_the_change)
    _, record = press_button(ready)
    assert not record["menu"]["running"] and "no longer in front" in record["menu"]["message"]
    assert "may have changed a setting" in record["menu"]["message"]  # one key arrived, no picture since
    assert ready.game.saved["Shadows"] == 3 and "Apply" not in ready.game.used and ready.engine._menu is None


@pytest.mark.parametrize("prepare, message", [
    (lambda rig, patch: patch.setattr(detector, "in_use", lambda *_: False), "Start the game"),
    (lambda rig, patch: rig.engine.store.games[APPID].update(advice=[]), "Optimize Now"),
    (lambda rig, patch: rig.engine.settings.api_keys.clear(), "API key"),
    (lambda rig, patch: rig.world.write(rig.world.install / "EasyAntiCheat/settings.json", "{}"), "anti-cheat"),
])
def test_when_the_ai_may_not_use_the_menu(ready, monkeypatch, prepare, message):
    prepare(ready, monkeypatch)
    result, record = press_button(ready)
    assert not result["ok"] and message in result["message"] and not record.get("menu") and ready.game.used == []


def test_a_crash_does_not_leave_the_menu_marked_as_running(ready):
    ready.engine.store.games[APPID]["menu"] = {"running": True, "message": "x"}
    ready.engine.store.save()

    async def go():
        engine = ready.new_engine()
        await engine.start()
        await engine.stop()
        return engine.store.games[APPID]["menu"]

    assert asyncio.run(go())["running"] is False
