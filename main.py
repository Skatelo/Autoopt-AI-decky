import logging
from pathlib import Path

import decky

from autoopt import ai_client, search
from autoopt.engine import Engine


class Plugin:
    engine: Engine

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
        if hasattr(self, "engine"):
            await self.engine.stop()

    # ---- called by the frontend

    async def get_state(self) -> dict:
        return self.engine.state()

    async def set_toggle(self, name: str, value: bool) -> dict:
        if name in ("auto_optimize", "web_search"):
            setattr(self.engine.settings, name, bool(value))
            self.engine.settings.save()
        return self.engine.state()

    async def save_keys(self, payload: dict) -> dict:
        try:
            self.engine.settings.update(payload)
        except ValueError as error:
            return {"ok": False, "message": str(error)}
        if not self.engine.settings.ready():
            return {"ok": False, "message": "No API key arrived. Type or paste it into AI API Key first."}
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

    async def game_closed(self, appid: str) -> None:
        await self.engine.game_closed(str(appid))

    async def launch_finished(self, appid: str) -> None:
        self.engine.launch_finished(str(appid))

    async def reoptimize(self, appid: str) -> dict:
        queued = await self.engine.enqueue(str(appid), "manual")
        return {"ok": queued, "message": "Queued" if queued else "Already queued, or not installed"}

    async def restore(self, appid: str) -> dict:
        return await self.engine.restore(str(appid))
