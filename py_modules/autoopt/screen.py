"""See a running game and press its keys, through gamescope and its X server.

gamescope writes a picture of the game on request. Input goes through XTEST, the X server's own test
input. Neither needs root, launch options or anything inside the game. Input is only ever sent while
gamescope says that this game is in front, so opening the Steam menu takes the controls back.
"""
from __future__ import annotations

import asyncio
import os
import struct
from pathlib import Path

from . import fps

SOCKETS = Path("/tmp/.X11-unix")
HOLD_SECONDS = 0.08  # games look at the keyboard once per frame, so shorter presses can be missed
GAP_SECONDS = 0.15
MAX_PICTURE = 12_000_000

# Key positions, the same on every keyboard layout.
KEYS = {
    "up": 111, "down": 116, "left": 113, "right": 114, "enter": 36, "escape": 9,
    "space": 65, "tab": 23, "q": 24, "e": 26, "page_up": 112, "page_down": 117,
}
_WHEEL = {"scroll_up": 4, "scroll_down": 5}
_CARDINAL = 6
_KEY_DOWN, _KEY_UP, _BUTTON_DOWN, _BUTTON_UP, _MOVE = 2, 3, 4, 5, 6


class Unavailable(Exception):
    """The game cannot be seen or controlled here. The message is shown to the user."""


class NotInFront(Unavailable):
    """Another window has the controls, for example the Steam menu."""


class _X:
    """The few X11 requests needed, on one connection."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader, self.writer = reader, writer
        self.root, self._sequence, self._xtest = 0, 0, 0
        self._atoms: dict[str, int] = {}

    @classmethod
    async def open(cls, path: Path) -> _X:
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            x = cls(reader, writer)
            writer.write(struct.pack("=BxHHHHxx", ord("l"), 11, 0, 0, 0))
            status, _, _, _, length = struct.unpack("=BBHHH", await reader.readexactly(8))
            setup = await reader.readexactly(length * 4)
            if status != 1:
                raise ConnectionError("the X server refused the connection")
            vendor, formats = struct.unpack_from("=H", setup, 16)[0], setup[21]
            x.root = struct.unpack_from("=I", setup, 32 + (vendor + 3) // 4 * 4 + formats * 8)[0]
            return x
        except BaseException:
            writer.close()
            raise

    def _send(self, opcode: int, detail: int, body: bytes = b"") -> None:
        body += b"\0" * (-len(body) % 4)
        self.writer.write(struct.pack("=BBH", opcode, detail, 1 + len(body) // 4) + body)
        self._sequence = (self._sequence + 1) & 0xFFFF

    async def _ask(self, opcode: int, detail: int, body: bytes = b"") -> bytes:
        self._send(opcode, detail, body)
        while True:
            head = await self.reader.readexactly(32)
            kind, sequence, length = head[0], *struct.unpack_from("=HI", head, 2)
            if kind == 1:
                head += await self.reader.readexactly(length * 4)
            if sequence == self._sequence and kind in (0, 1):
                if kind == 0:
                    raise ConnectionError(f"X error {head[1]}")
                return head

    async def _atom(self, name: str) -> int:
        if name not in self._atoms:
            raw = name.encode()
            answer = await self._ask(16, 0, struct.pack("=Hxx", len(raw)) + raw)
            self._atoms[name] = struct.unpack_from("=I", answer, 8)[0]
        return self._atoms[name]

    async def numbers(self, name: str) -> tuple[int, ...]:
        """A list of numbers stored on the root window. Empty if it is not set."""
        answer = await self._ask(20, 0, struct.pack("=IIIII", self.root, await self._atom(name), _CARDINAL, 0, 64))
        count = struct.unpack_from("=I", answer, 16)[0] if answer[1] == 32 else 0
        return struct.unpack_from(f"={count}I", answer, 32)

    async def size(self, window: int) -> tuple[int, int, int, int]:
        """x, y, width and height of a top-level window."""
        return struct.unpack_from("=hhHH", await self._ask(14, 0, struct.pack("=I", window)), 12)

    async def fake(self, kind: int, detail: int, x: int = 0, y: int = 0) -> None:
        if not self._xtest:
            answer = await self._ask(98, 0, struct.pack("=Hxx", 5) + b"XTEST")
            if not answer[8]:
                raise Unavailable("This system does not accept test input")
            self._xtest = answer[9]
        self._send(self._xtest, 2, struct.pack("=BBxxII8xhh7xB", kind, detail, 0, 0, x, y, 0))
        await self._ask(43, 0)  # returns once the server has handled the input


def _display(numbers: tuple[int, ...]) -> str:
    """gamescope stores the display name, such as ":1", as the bytes of a few numbers."""
    return struct.pack(f"={len(numbers)}I", *numbers).split(b"\0")[0].decode("ascii", "replace")


class Screen:
    """One running game. Use as ``async with Screen(appid) as screen``."""

    def __init__(self, appid: str, runtime: Path | None = None, sockets: Path = SOCKETS):
        self.appid, self.sockets = int(appid), sockets
        self.runtime = runtime or Path(f"/run/user/{os.getuid()}")
        self._picture = self.runtime / "autoopt-screen.png"  # in memory, readable by this user only
        self._x: dict[str, _X] = {}
        self._steam: _X | None = None  # the X server that carries gamescope's state
        self._wayland: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        self._shown = (0, 0)  # size of the last picture

    async def __aenter__(self) -> Screen:
        try:
            for path in sorted(self.sockets.glob("X*")):
                try:
                    x = await asyncio.wait_for(self._open(path.name[1:]), 3)
                    if await x.numbers("GAMESCOPE_FOCUSED_APP"):
                        self._steam = x
                        break
                except (OSError, EOFError, asyncio.TimeoutError, struct.error):
                    continue
            if not self._steam:
                raise Unavailable("The AI can only use a game's menu in Game Mode")
            try:
                self._wayland = await fps._connect(self.runtime)
            except fps.Unavailable:
                raise Unavailable("This SteamOS version cannot take the pictures this needs. Update SteamOS.") from None
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_) -> None:
        for x in self._x.values():
            x.writer.close()
        if self._wayland:
            self._wayland[1].close()
        self._picture.unlink(missing_ok=True)

    async def _open(self, number: str) -> _X:
        if number not in self._x:
            self._x[number] = await _X.open(self.sockets / f"X{number}")
        return self._x[number]

    async def _front(self) -> tuple[_X, int]:
        """The X server and window of the game. Raises NotInFront if something else has the controls."""
        if await self._steam.numbers("GAMESCOPE_FOCUSED_APP") != (self.appid,):
            raise NotInFront("The game is not in front")
        window = await self._steam.numbers("GAMESCOPE_FOCUSED_WINDOW")
        display = _display(await self._steam.numbers("GAMESCOPE_FOCUS_DISPLAY"))
        if not window or not display[1:].isdigit():
            raise NotInFront("The game is not in front")
        return await self._open(display[1:]), window[0]

    async def in_front(self) -> bool:
        try:
            await self._front()
        except NotInFront:
            return False
        return True

    async def picture(self) -> bytes:
        """What the game shows, as PNG, without the Steam interface on top."""
        await self._front()
        self._picture.unlink(missing_ok=True)
        reader, writer = self._wayland
        writer.write(fps._message(fps._CONTROL, 2, fps._string(os.fsencode(self._picture)) + struct.pack("=II", 1, 0)))

        async def taken() -> None:
            while True:
                target, opcode, _ = await fps._read(reader)
                if target == fps._DISPLAY and opcode == 0:
                    raise ConnectionError("gamescope refused the request")
                if target == fps._CONTROL and opcode == 2:
                    return

        try:
            await asyncio.wait_for(taken(), 15)
            data = await asyncio.to_thread(self._picture.read_bytes)
        except (asyncio.TimeoutError, OSError):
            raise Unavailable("SteamOS did not return a picture of the game") from None
        if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) < 24:
            raise Unavailable("SteamOS returned an unusable picture of the game")
        if len(data) > MAX_PICTURE:
            raise Unavailable("The picture of the game is too large. Choose a lower screen resolution for it in Steam.")
        self._shown = struct.unpack_from(">II", data, 16)
        return data

    async def press(self, key: str) -> None:
        x, _ = await self._front()
        down, up, code = (_BUTTON_DOWN, _BUTTON_UP, _WHEEL[key]) if key in _WHEEL else (_KEY_DOWN, _KEY_UP, KEYS[key])
        await self._hold(x, down, up, code)

    async def click(self, across: float, down: float) -> None:
        """Click a point of the last picture, given as fractions of its width and height."""
        x, window = await self._front()
        left, top, width, height = await x.size(window)
        shown_width, shown_height = self._shown
        # gamescope enlarges the window until it fills the screen in one direction and centers it.
        scale = min(shown_width / width, shown_height / height)
        column = (across * shown_width - (shown_width - width * scale) / 2) / scale
        line = (down * shown_height - (shown_height - height * scale) / 2) / scale
        if not (0 <= column < width and 0 <= line < height):
            return  # on the black border
        await x.fake(_MOVE, 0, left + int(column), top + int(line))
        await asyncio.sleep(GAP_SECONDS)
        await self._hold(x, _BUTTON_DOWN, _BUTTON_UP, 1)

    @staticmethod
    async def _hold(x: _X, down: int, up: int, code: int) -> None:
        try:
            await x.fake(down, code)
            await asyncio.sleep(HOLD_SECONDS)
        finally:  # never leave a key pressed, not even when the player stops this
            await asyncio.shield(x.fake(up, code))
        await asyncio.sleep(GAP_SECONDS)
