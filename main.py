import logging
from pathlib import Path

import decky

from autoopt import ai_client, search
from autoopt.engine import Engine
from autoopt.phone import PhonePage


class Plugin:
    engine: Engine
    phone: PhonePage | None = None

    async def _main(self):
        self.engine = Engine(
            home=Path(decky.DECKY_USER_HOME),
            decky_home=Path(decky.DECKY_HOME),
            settings_dir=Path(decky.DECKY_PLUGIN_SETTINGS_DIR),
            emit=decky.emit,
            log=decky.logger,
        )
        decky.logger.setLevel(logging.INFO)
        await self.engine.start()

    async def _unload(self):
        await self.phone_stop()
        if hasattr(self, "engine"):
            await self.engine.stop()

    # ---- called by the frontend

    async def get_state(self) -> dict:
        return self.engine.state()

    async def set_toggle(self, name: str, value: bool) -> dict:
        if name in ("auto_optimize", "web_search", "driver", "updates"):
            setattr(self.engine.settings, name, bool(value))
            self.engine.settings.save()
        if name == "driver" and not value:
            await self.engine.release_clock()
        return self.engine.state()

    async def save_keys(self, payload: dict) -> dict:
        try:
            self.engine.settings.update(payload)
        except ValueError as error:
            return {"ok": False, "message": str(error)}
        return {"ok": True, "message": "Saved"}

    async def forget_key(self, kind: str, provider: str) -> dict:
        settings = self.engine.settings
        (settings.search_keys if kind == "search" else settings.api_keys).pop(provider, None)
        settings.save()
        return {"ok": True, "message": "Key removed"}

    async def test_connection(self) -> dict:
        try:
            message = await ai_client.test(self.engine.settings)
        except ai_client.AIError as error:
            return {"ok": False, "message": str(error)}
        await self.engine.keys_changed()
        settings, ok = self.engine.settings, True
        if settings.web_search:
            ok, note = await search.check(settings.search_provider, settings.search_keys)
            message = f"{message} {note}".strip()
        return {"ok": ok, "message": message}

    async def phone_start(self) -> dict:
        """Open the page where a phone can enter the keys. The link goes only to the QR window, never to the log."""
        self.phone = self.phone or PhonePage(
            self._phone_info, self._phone_save, self.test_connection, self._phone_report
        )
        try:
            return {"ok": True, "message": "", "url": await self.phone.start()}
        except OSError as error:
            return {"ok": False, "message": f"{error.strerror or error}. Connect to Wi-Fi and try again.", "url": ""}

    async def phone_stop(self, url: str = "") -> None:
        if self.phone:
            self.phone.stop(url)

    def _phone_info(self) -> dict:
        shown = self.engine.settings.public()
        return {
            "provider": shown["provider"],
            "base_url": shown["base_url"],
            "search_provider": shown["search_provider"],
            "saved": list(shown["key_hints"]),
            "search_saved": list(shown["search_key_hints"]),
        }

    async def _phone_save(self, fields: dict) -> dict:
        fields = {name: str(value or "") for name, value in fields.items()}
        provider = fields.get("provider", "")
        payload = {"provider": provider, "api_key": fields.get("api_key"), "model": self.engine.settings.models.get(provider)}
        if provider == "openrouter":
            payload["base_url"] = fields.get("base_url")
        if fields.get("search_key"):  # without a key the search choice stays as it is
            payload |= {"search_provider": fields.get("search_provider"), "search_key": fields["search_key"]}
        return await self.save_keys(payload)

    async def _phone_report(self, state: str, message: str) -> None:
        try:
            await decky.emit("autoopt_phone", state, message)
        except Exception as error:  # the phone still needs its answer
            decky.logger.warning("Could not reach the UI: %r", error)

    async def game_closed(self, appid: str) -> None:
        await self.engine.game_closed(str(appid))

    async def game_starting(self, appid: str) -> None:
        await self.engine.game_starting(str(appid))

    async def launch_finished(self, appid: str) -> None:
        self.engine.launch_finished(str(appid))

    async def reoptimize(self, appid: str) -> dict:
        queued = await self.engine.enqueue(str(appid), "manual")
        return {"ok": queued, "message": "Queued" if queued else "Already queued, or not installed"}

    async def optimize_games(self, appids: list[str]) -> dict:
        return await self.engine.pick([str(appid) for appid in appids])

    async def driver_news(self) -> str:
        return await self.engine.driver_news()

    async def driver_jobs(self) -> list[str]:
        return self.engine.driver_jobs()

    async def driver_options(self, appid: str, current: str) -> str:
        return self.engine.driver_options(str(appid), str(current))

    async def driver_written(self, appid: str, current: str) -> None:
        await self.engine.driver_written(str(appid), str(current))

    async def update_plan(self, skip: list[str], force: bool) -> dict:
        return await self.engine.update_plan([str(name) for name in skip], bool(force))

    async def update_anr(self) -> dict | None:
        return await self.engine.update_anr()

    async def update_start(self, tool: str, version: str) -> str:
        return await self.engine.update_start(str(tool), str(version))

    async def update_report(self, tools: list[dict]) -> str:
        return self.engine.updates.report(tools)

    async def update_plugins(self) -> list[dict]:
        return self.engine.updates.before_plugins()

    async def menu_start(self, appid: str) -> dict:
        return await self.engine.menu_start(str(appid))

    async def menu_stop(self) -> None:
        await self.engine.menu_stop()

    async def set_framegen(self, appid: str, multiplier: int) -> dict:
        return await self.engine.set_framegen(str(appid), int(multiplier))

    async def set_artifact(self, appid: str, kind: int) -> dict:
        return await self.engine.set_artifact(str(appid), int(kind))

    async def set_pace(self, appid: str, on: bool) -> dict:
        return await self.engine.set_pace(str(appid), bool(on))

    async def set_pair(self, appid: str, on: bool) -> dict:
        return await self.engine.set_pair(str(appid), bool(on))

    async def set_pace_by(self, appid: str, by: int) -> dict:
        return await self.engine.set_pace_by(str(appid), int(by))

    async def steam_limit(self, fps: int, limits: bool) -> None:
        await self.engine.steam_limit(int(fps), bool(limits))

    async def live(self) -> dict:
        return await self.engine.live()

    async def counter(self) -> dict:
        return await self.engine.counter()

    async def set_upgrade(self, appid: str, choice: int) -> dict:
        return await self.engine.set_upgrade(str(appid), int(choice))

    async def restore(self, appid: str) -> dict:
        return await self.engine.restore(str(appid))
