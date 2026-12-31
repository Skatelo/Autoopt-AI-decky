import json
import logging
import sys
import types
from pathlib import Path

import pytest

# ``decky`` exists only inside Decky Loader.
_decky = types.ModuleType("decky")
_decky.logger = logging.getLogger("decky")
sys.modules.setdefault("decky", _decky)

from autoopt import detector, net  # noqa: E402

APPID = "1091500"
UE_DIR = "AppData/Local/Game/Saved/Config/WindowsClient"

USER_SETTINGS = (
    "; user file\r\n"
    "[ScalabilityGroups]\r\n"
    "sg.ShadowQuality=3\r\n"
    "sg.TextureQuality=2\r\n"
    "\r\n"
    "[/Script/Game.GameUserSettings]\r\n"
    "bUseVSync=True\r\n"
    "bMotionBlur=True\r\n"
    "bFrameGeneration=False\r\n"
    "ResolutionSizeX=1280\r\n"
    "FrameRateLimit=0.000000\r\n"
    "PlayerName=SecretName\r\n"
)


class World:
    """A synthetic home folder with two Steam libraries and one Unreal game on the SD card."""

    def __init__(self, tmp: Path):
        self.home = tmp / "home"
        self.steam = self.home / ".local/share/Steam"
        self.card = tmp / "sdcard"
        self.decky = self.home / "homebrew"
        self.settings = self.decky / "settings/autoopt-ai"
        for library in (self.steam, self.card):
            (library / "steamapps/common").mkdir(parents=True)
        self.write(
            self.steam / "steamapps/libraryfolders.vdf",
            f'"libraryfolders"\n{{\n "0" {{ "path" "{self.steam}" }}\n "1" {{ "path" "{self.card}" }}\n}}\n',
        )
        self.add_game(APPID, "Test Game", self.card)
        self.install = self.card / "steamapps/common/Test Game"
        self.user = self.card / f"steamapps/compatdata/{APPID}/pfx/drive_c/users/steamuser"
        self.write(self.install / "Game/Binaries/Win64/Game-Shipping.exe", "MZ")
        self.config = self.write(self.user / UE_DIR / "GameUserSettings.ini", USER_SETTINGS)
        self.engine_ini = self.write(self.user / UE_DIR / "Engine.ini", "[Core.System]\nPaths=../../../Engine/Content\n")

    @staticmethod
    def write(path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def add_game(self, appid: str, name: str, library: Path, flags: int = 4) -> None:
        self.write(
            library / f"steamapps/appmanifest_{appid}.acf",
            f'"AppState"\n{{\n "appid" "{appid}"\n "name" "{name}"\n "StateFlags" "{flags}"\n'
            f' "installdir" "{name}"\n "buildid" "7"\n}}\n',
        )
        (library / "steamapps/common" / name).mkdir(exist_ok=True)

    def launch_options(self, value: str) -> Path:
        return self.write(
            self.steam / "userdata/1/config/localconfig.vdf",
            '"UserLocalConfigStore" { "Software" { "Valve" { "Steam" { "apps" { '
            f'"{APPID}" {{ "LaunchOptions" "{value}" }} }} }} }} }} }}',
        )

    def game(self) -> detector.Game:
        return detector.installed_games(self.steam)[APPID]

    def scan(self) -> detector.Scan:
        return detector.scan_game(self.game(), self.steam, self.home)

    def stack(self) -> dict[str, dict]:
        found = detector.detect_stack(self.home, self.decky, self.steam, self.game(), self.scan())
        return {item["id"]: item for item in found}


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def blocked(method, url, **_):
        raise AssertionError(f"unexpected request to {url}")

    monkeypatch.setattr(net, "request", blocked)


@pytest.fixture
def web(monkeypatch):
    """Answer requests by URL substring. Values: str, dict, Exception or a callable."""
    routes, calls = {}, []

    async def fake(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        for part, answer in routes.items():
            if part in url:
                if callable(answer) and not isinstance(answer, type):
                    answer = answer(kwargs)
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, str) else json.dumps(answer)
        raise net.HttpError(404, "")

    monkeypatch.setattr(net, "request", fake)
    return types.SimpleNamespace(routes=routes, calls=calls)
