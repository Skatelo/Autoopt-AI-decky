"""The zero-touch pipeline: watch, queue, scan, research, ask, validate, back up, write."""
from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import ai_client, anr_files, clarity, cores, detector, drivers, fps, menu, native, pace, pairing, patcher, prompt, screen, search, shortcuts, updates
from .store import GameStore, Settings

WATCH_SECONDS = 30
TICK_SECONDS = 5
HOLD_SECONDS = 0.5  # between two looks whether a scene is too heavy for Steam's Frame Limit
LIVE_SECONDS = 3  # of play behind one live reading in the panel
COUNTER_SECONDS = 2  # the FPS counter's program must survive this long
SETTLE_SECONDS = 4  # games and launchers may still be writing their config right after exit
START_GRACE = 90
RETRY_DELAYS = (300, 1800, 7200)

# Automatic triggers never touch a game in one of these states again.
FINISHED = {"optimized", "restored"}
# Give up on a game after this many failed answers, so it cannot use up API credit forever.
MAX_FAILURES = 5
MAX_TUNES = 3  # corrections after play tests. The last one may only lower, so that it cannot end too slow.
NON_STEAM = "non-steam"  # in the list of known games: non-Steam games are part of the baseline
_FRAME_GEN = re.compile(r"frame_?gen|dlssg|fsr3?_?fg", re.I)
_OFF = {"0", "false", "off", "no", "none", ""}
# Other settings make the comparison of the old and the new graphics driver pointless.
_NO_COMPARISON = {"old_driver": None, "driver_test": ""}
AUTO, ON, OFF, LABEL = range(4)  # the player's choice for the upscaler upgrade
_NEW_DRIVER = "The graphics driver changed. The next session warms it up, the one after that is measured again."


def _predicted(plan: dict, sources: list[str]) -> bool:
    """Neither tests nor recommended settings of this game were found."""
    return not plan["tested"] or not set(sources) - search.GENERAL_SITES


def _merge(old: list[dict], new: list[dict]) -> list[dict]:
    """The list of changes after a correction: the first original value and the newest one."""
    changes = {(item["file"], item["section"], item["key"]): item for item in old}
    for item in new:
        place = item["file"], item["section"], item["key"]
        changes[place] = {**item, "old": changes[place]["old"]} if place in changes else item
    return [item for item in changes.values() if item["old"] != item["new"]]


def _own_framegen(scan: detector.Scan) -> bool:
    """Did the player switch the game's own frame generation on?"""
    for config in scan.configs:
        try:
            if any(map(patcher.framegen_on, patcher.read_entries(patcher.decode(config.path.read_bytes())[0], config.path.name))):
                return True
        except (OSError, patcher.PatchError):
            continue
    return False


class Engine:
    def __init__(
        self,
        *,
        home: Path,
        decky_home: Path,
        settings_dir: Path,
        emit: Callable[..., Awaitable[None]],
        log,
    ):
        settings_dir.mkdir(parents=True, exist_ok=True)
        self.home, self.decky_home, self.settings_dir = home, decky_home, settings_dir
        self.settings = Settings(settings_dir)
        self.store = GameStore(settings_dir)
        self.backups = patcher.Backups(settings_dir / "backups")
        self.updates = updates.Updates(home, decky_home, settings_dir)
        self.steam = detector.steam_root(home)
        self.hardware: dict = {}
        self.installed: dict[str, detector.Game] = {}
        self.busy = ""
        self._emit, self._log = emit, log
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._queued: set[str] = set()
        self._waiting: dict[str, dict] = {}  # games to optimize once they are closed
        self._missing: dict[str, int] = {}
        self._lock = asyncio.Lock()  # one writer at a time: optimize or restore
        self._pairing = asyncio.Lock()  # not the one above: a starting game cannot wait for an AI's answer
        self._tasks: list[asyncio.Task] = []
        self._meters: dict[str, tuple[asyncio.Task, fps.Meter, str]] = {}  # running games being measured
        self._live: dict[str, dict] = {}  # what MAKO said it was doing in them
        self._fps_problem = ""
        self._menu: tuple[str, asyncio.Task] | None = None  # the game whose menu the AI is using
        self.clock = drivers.Clock()
        self._clocked = ""  # the running game whose clock was looked at
        self._trial: drivers.Trial | None = None
        self._boosted = False  # is the clock raised for a heavy scene right now?
        self._clocking = asyncio.Lock()
        self._pacing: dict[str, tuple[asyncio.Task, pace.Matcher]] = {}  # the running game the screen follows
        self._pace_problem = ""
        self._steam: tuple[int, bool] | None = None  # the Frame Limit or refresh rate that the player set in Steam
        self._crashed = False  # the screen was released, but gamescope does not have Steam's setting again yet
        self._fitting = asyncio.Lock()  # the panel and the watcher may both change whom the screen follows
        self._seen: dict[str, list[str]] = {}  # frame generation in the running games, at every look
        self._logs: dict[str, tuple[list[Path], list[Path], list[int]]] = {}  # where ANR and HelixSR write their logs, and the shown frames per real one they told
        self._drivers_checked = asyncio.Event()
        self._held = settings_dir / "clock_held"  # exists while the clock is raised, so that a crash cannot leave it so
        self._fitted = settings_dir / "screen_fitted"  # the same for the refresh rate

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        imported = self.settings.import_keys_env()
        if imported:
            self._log.info("Imported from keys.env: %s", ", ".join(imported))
        for record in self.store.games.values():
            if record.get("status") in ("queued", "working"):  # interrupted by a restart
                record["status"] = "error"
                record["message"] = "Interrupted. It will be retried."
                record["retry_at"] = patcher.now()
            if record.get("menu", {}).get("running"):
                record["menu"].update(running=False, message="Interrupted")
            for old in ("pace_fps", "pace_text", "pace_guess", "pace_started"):  # until version 1.22 it was an FPS limit
                record.pop(old, None)
        await self.release_clock()
        await self.release_screen()
        self.hardware = await asyncio.to_thread(self._detect)
        self._check_drivers()
        self._drivers_checked.set()
        self._log.info("Hardware: %s, %s, %s Hz", self.hardware["name"], self.hardware["gpu"], self.hardware["refresh_hz"])
        self._tasks = [
            asyncio.create_task(self._forever(self.watch_installs, WATCH_SECONDS)),
            asyncio.create_task(self._forever(self.tick, TICK_SECONDS)),
            asyncio.create_task(self._forever(self._work_once, 0)),
            asyncio.create_task(self._forever(self.watch_fps, TICK_SECONDS)),
        ]

    async def stop(self) -> None:
        await self.menu_stop()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for appid in list(self._meters):
            await self._stop_measuring(appid)
        await self.release_clock()
        await self.release_screen()
        await asyncio.to_thread(native.helper.close)

    @staticmethod
    def _detect() -> dict:
        return {**detector.detect_hardware(), "drivers": drivers.versions()}

    async def _forever(self, step: Callable[[], Awaitable[None]], pause: float) -> None:
        while True:
            try:
                await step()
            except Exception as error:  # one bad game or file must not stop the plugin
                self._log.error("%s failed: %s", step.__name__, self.settings.redact(repr(error)))
                await asyncio.sleep(1)
            await asyncio.sleep(pause)

    async def _notify(self, record: dict, toast: str = "") -> None:
        try:
            await self._emit("autoopt_update", self._public(record), toast)
        except Exception as error:
            self._log.warning("Could not reach the UI: %r", error)

    async def _set(self, appid: str, toast: str = "", **fields) -> dict:
        record = self.store.update(appid, **fields)
        await self._notify(record, toast)
        return record

    # ------------------------------------------------------------ updates of the upscalers and frame generators

    async def _playing(self) -> bool:
        return bool(self._meters) or bool(await asyncio.to_thread(detector.running_games))

    async def update_plan(self, skip: list[str], force: bool) -> dict:
        """Empty if it is not the time to update anything."""
        if not force and not (self.settings.updates and self.updates.due(time.time())):
            return {}
        if await self._playing():
            return {"message": "Close your game first. Nothing is updated while you play."} if force else {}
        return await self.updates.plan(skip, force)

    async def update_anr(self) -> dict | None:
        """Apex Neural Rendering from its own installer belongs to no plugin."""
        found = []
        for game in list(self.installed.values()):
            scan = await asyncio.to_thread(detector.scan_game, game, self.steam, self.home)
            if game.install_dir:
                found += await asyncio.to_thread(anr_files.folders, game.install_dir, scan)
        return await self.updates.anr(found, self._playing)

    async def update_start(self, tool: str, version: str) -> str:
        """"yes", "no" (tried too often), or "later", because a game was started in the meantime."""
        if await self._playing():
            return "later"
        return "yes" if await asyncio.to_thread(self.updates.start, tool, version) else "no"

    # ------------------------------------------------------------ triggers

    def _allowed(self, record: dict) -> bool:
        """With Auto-Optimize off, only the games the player picked."""
        return self.settings.auto_optimize or bool(record.get("picked"))

    def _wanted(self, appid: str, trigger: str) -> bool:
        if trigger == "manual":
            return True
        record = self.store.games.get(appid, {})
        if record.get("rolled_back") or record.get("failures", 0) >= MAX_FAILURES:
            return False
        return self._allowed(record) and (trigger == "tune" or record.get("status") not in FINISHED)

    async def pick(self, appids: list[str]) -> dict:
        """Optimize these games now, without starting them."""
        if not self.settings.ready():
            return {"ok": False, "message": "Add an AI API key first"}
        queued = 0
        for appid in dict.fromkeys(appids):
            queued += await self.enqueue(appid, "manual")
        if not queued:
            return {"ok": False, "message": "Already queued, or not installed"}
        return {"ok": True, "message": f"{queued} game{'' if queued == 1 else 's'} queued. You can keep using the device."}

    async def enqueue(self, appid: str, trigger: str) -> bool:
        """trigger: "install", "close", "retry", "tune" (after a play test) or "manual"."""
        if appid in self._queued or appid == self.busy or not self._wanted(appid, trigger):
            return False
        game = self.installed.get(appid)
        if not game:
            await self._refresh()
            game = self.installed.get(appid)
        if not game or appid in self._queued:
            return False
        self._queued.add(appid)
        chosen = {"picked": True, "rolled_back": False} if trigger == "manual" else {}
        await self._set(appid, name=game.name, status="queued", message="", retry_at=0, **chosen)
        self._queue.put_nowait((appid, trigger))
        return True

    async def game_closed(self, appid: str) -> None:
        wait = self._waiting.pop(appid, None)
        self.store.games.get(appid, {}).pop("attempts", None)
        if appid not in self._meters:  # closed so fast that it was never seen running
            await self._check_start(appid)
        await self.enqueue(appid, "tune" if wait and wait["trigger"] == "tune" else "close")

    def launch_finished(self, appid: str) -> None:
        """Steam finished *starting* the game. Wait for the process, then for its exit."""
        self._mark_start(appid)
        if appid not in self._queued and self._wanted(appid, "close"):
            self._waiting.setdefault(appid, {"since": time.monotonic(), "seen": False, "trigger": "close"})

    async def tick(self) -> None:
        for appid, wait in list(self._waiting.items()):
            if await self._in_use(appid):
                wait["seen"] = True
            elif wait["seen"] or time.monotonic() - wait["since"] > START_GRACE:
                self._waiting.pop(appid, None)
                if wait["seen"] or wait["trigger"] != "close":
                    await self.enqueue(appid, wait["trigger"])
        for appid, record in list(self.store.games.items()):
            if record.get("status") in ("error", "postponed") and 0 < record.get("retry_at", 0) <= patcher.now():
                if not await self.enqueue(appid, "retry"):
                    record["retry_at"] = 0

    async def _in_use(self, appid: str) -> bool:
        game = self.installed.get(appid)
        if game:
            return await asyncio.to_thread(detector.in_use, game, self.steam)
        return await asyncio.to_thread(detector.is_running, appid)

    async def _refresh(self) -> None:
        self.steam = detector.steam_root(self.home)
        other = await asyncio.to_thread(shortcuts.games, self.steam, self.home)
        self.installed = other | await asyncio.to_thread(detector.installed_games, self.steam)

    async def watch_installs(self) -> None:
        await self._refresh()
        ready = {appid for appid, game in self.installed.items() if game.installed}
        if self.store.known is None:
            self.store.known = ready | {NON_STEAM}
            self.store.save()
            return
        if NON_STEAM not in self.store.known:  # updated from a version that ignored these games
            self.store.known |= {NON_STEAM, *(appid for appid in ready if self.installed[appid].shortcut)}
            self.store.save()
        new = ready - self.store.known
        if new:
            self.store.known |= new
            self.store.save()
            for appid in sorted(new):
                await self.enqueue(appid, "install")
        await self._forget_uninstalled()

    async def _forget_uninstalled(self) -> None:
        """A reinstalled game counts as new, but an ejected SD card is not an uninstall."""
        mounted = {str(path) for path in await asyncio.to_thread(detector.libraries, self.steam)}
        for appid, record in list(self.store.games.items()):
            gone = appid not in self.installed and record.get("library") in mounted
            self._missing[appid] = self._missing.get(appid, 0) + 1 if gone else 0
            if self._missing[appid] >= 2 and record.get("status") != "uninstalled":
                self.store.known.discard(appid)
                record.update(status="uninstalled", message="", rolled_back=False, failures=0, tuned=False, fps={}, advice=[], menu={}, ran=False,
                              picked=False, tunes=0, test="", predicted=False, driver=[], clock=None, warmup=False, picture=[],
                              upgrade={}, upgrade_choice=AUTO, upgradable="", artifact=0, pair=True, **_NO_COMPARISON)
                self.store.save()

    async def keys_changed(self) -> None:
        """Games that were only waiting for a working key can go now."""
        if self.settings.ready():
            for appid, record in list(self.store.games.items()):
                if record.get("status") == "needs_key":
                    await self.enqueue(appid, "retry")

    # ------------------------------------------------------------ worker

    async def _work_once(self) -> None:
        appid, trigger = await self._queue.get()
        self._queued.discard(appid)
        self.busy = appid
        try:
            async with self._lock:
                if self._wanted(appid, trigger):
                    await self.optimize(appid, trigger)
                elif trigger == "tune":
                    await self._settle(appid)
                elif not self.store.games.get(appid, {}).get("rolled_back"):  # switched off in the meantime
                    await self._set(appid, status="skipped", message="Auto-Optimize is off")
        finally:
            self.busy = ""
        if trigger == "close":  # the session was measured, but its end was noticed here first
            await self._after_play(appid)

    async def optimize(self, appid: str, trigger: str) -> None:
        game = self.installed.get(appid)
        if not game:
            await self._set(appid, status="error", message="Game is not installed", retry_at=0)
            return
        if trigger in ("close", "tune"):
            await asyncio.sleep(SETTLE_SECONDS)
        if await self._in_use(appid):
            await self._wait_for_close(appid, trigger)
            return
        await self._stop_measuring(appid)  # this session still belongs to the old settings
        await self._pair(appid)
        if trigger == "tune":
            await self._correct(game)
            return
        try:
            await self._optimize(game, trigger)
        except ai_client.KeyProblem as error:
            await self._set(appid, status="needs_key", message=str(error), retry_at=0)
        except ai_client.Unavailable as error:
            await self._fail(appid, str(error), retry=True, wait=error.wait)
            await self._postpone_queue(appid)
        except (ai_client.AIError, patcher.PlanError, patcher.PatchError) as error:
            await self._fail(appid, str(error), retry=False)
        except OSError as error:
            await self._fail(appid, f"File error: {error.strerror or error}", retry=False)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._log.error("Optimizing %s: %s", appid, self.settings.redact(repr(error)))
            await self._fail(appid, "Unexpected error, see the plugin log", retry=False)

    async def _correct(self, game: detector.Game) -> None:
        """Adjust the settings after a play test. The game is optimized already, so a failure here changes nothing."""
        try:
            await self._optimize(game, "tune")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._log.warning("Game %s not corrected: %s", game.appid, self.settings.redact(repr(error)))
            await self._settle(game.appid, "The correction after your play test did not work. It is tried again after the next session.")

    async def _settle(self, appid: str, message: str = "") -> None:
        """Back to the finished state a game had before its correction."""
        record = self.store.games[appid]
        if record.get("rolled_back"):
            return
        advice = record.get("advice") and not record.get("changes")
        await self._set(appid, status="advice" if advice else "optimized", message=message)

    async def _postpone_queue(self, failed: str) -> None:
        """The provider is busy or its daily limit is reached: the other games would only fail as well."""
        again = self.store.games[failed].get("retry_at") or patcher.now() + RETRY_DELAYS[-1]
        hours = round((again - patcher.now()) / 3600)
        when = f"in about {hours} hour{'' if hours == 1 else 's'}" if hours else "in a few minutes"
        message = f"Your AI provider is busy or at its limit. AutoOpt continues by itself {when}."
        while not self._queue.empty():
            appid, trigger = self._queue.get_nowait()
            self._queued.discard(appid)
            if trigger == "tune":
                await self._settle(appid)
            else:
                await self._set(appid, status="postponed", retry_at=again, message=message)

    async def _wait_for_close(self, appid: str, trigger: str) -> None:
        self._waiting[appid] = {"since": time.monotonic(), "seen": True, "trigger": trigger}
        await self._set(appid, status="waiting", message="Waiting for the game to close")

    async def _fail(self, appid: str, message: str, retry: bool, wait: float = 0) -> None:
        record = self.store.games.get(appid, {})
        limited = wait > RETRY_DELAYS[0]  # a daily limit is no failure of this game, so it does not use up its attempts
        attempts = record.get("attempts", 0) + (not limited)
        again = retry and attempts <= len(RETRY_DELAYS)
        delay = wait + 60 if limited else RETRY_DELAYS[attempts - 1] if again else 0
        self._log.warning("Game %s not optimized: %s", appid, self.settings.redact(message))
        await self._set(
            appid,
            status="error",
            message=self.settings.redact(message),
            attempts=attempts,
            failures=record.get("failures", 0) + (not retry),
            retry_at=patcher.now() + int(delay) if again else 0,
        )

    async def _optimize(self, game: detector.Game, trigger: str) -> None:
        appid = game.appid
        await self._set(
            appid, name=game.name, library=str(game.library), status="working", message="Scanning config files",
            **({"ran": True} if trigger == "close" else {}),
        )
        self.hardware = await asyncio.to_thread(self._detect)
        scan = await asyncio.to_thread(detector.scan_game, game, self.steam, self.home)
        stack = await asyncio.to_thread(self._stack, game, scan)
        await self._set(appid, stack=stack, engine=scan.engine, upgradable=self._upgradable(game, scan, stack), **({} if trigger == "tune" else {"picture": []}))
        width, _, height = self.hardware["resolution"].partition("x")
        context = patcher.Context(
            pixels=int(width) * int(height) if width.isdigit() and height.isdigit() else 0,
            stack=stack,
            refresh_hz=self.hardware["refresh_hz"],
            pool_limit_mb=max(2048, int(self.hardware["vram_mb"] * 0.6)),
            allow_new_keys=not scan.anticheat,
        )

        files: dict[str, tuple[detector.ConfigFile, bytes, str, str, bytes]] = {}
        described = []
        for config in scan.configs:
            try:
                data = await asyncio.to_thread(config.path.read_bytes)
                text, encoding, bom = patcher.decode(data)
                entries = patcher.read_entries(text, config.path.name)
            except (OSError, patcher.PatchError) as error:
                self._log.info("Skipping %s: %s", config.id, error)
                scan.unreadable.insert(0, config.path.name)
                continue
            context.own_framegen |= any(map(patcher.framegen_on, entries))
            unreal = config.ue_engine and context.allow_new_keys
            if unreal or any(map(patcher.is_editable, entries)):
                files[config.id] = (config, data, text, encoding, bom)
                described.append(prompt.describe_file(config.id, entries, unreal))
        if not files and trigger == "tune" and not self.store.games[appid].get("advice"):
            await self._settle(appid)  # the files are out of reach right now
            return
        if not files:
            self._log.info("No config for %s: played=%s unreadable=%s", appid, scan.played, scan.unreadable[:5])
            await self._advise(game, context, scan, trigger, self._notes(appid, scan, context))
            return
        if not self.settings.ready():
            await self._set(appid, status="needs_key", message="Add an AI API key to optimize this game")
            return

        plan, sources, cited = await self._ask(
            game, context, described, prompt.SYSTEM, patcher.PLAN_SCHEMA, patcher.parse_plan, self._notes(appid, scan, context)
        )

        # ---- validate and patch in memory
        changes, applied, rejected, own_framegen = [], [], [], False
        for edit in plan["edits"]:
            if edit["file"] not in files:
                rejected.append({**edit, "why": "unknown file"})
        for config_id, (config, data, text, encoding, bom) in files.items():
            edits = [edit for edit in plan["edits"] if edit["file"] == config_id]
            patch = patcher.patch_text(text, config.path.name, edits, context, config.ue_engine)
            rejected += patch.rejected
            own_framegen |= any(map(patcher.framegen_on, patcher.read_entries(patch.text, config.path.name)))
            applied += [{"file": config_id, **item} for item in patch.applied]
            if patch.text != text:
                changes.append(patcher.Change(config, data, bom + patch.text.encode(encoding)))
        for item in rejected:
            self._log.info("Rejected %s [%s]: %s", item["key"][:80], item["file"][:200], item["why"])

        # ---- write
        if await self._in_use(appid):
            await self._wait_for_close(appid, trigger)
            return
        record = self.store.games[appid]
        if trigger != "manual" and not self._allowed(record):
            if trigger == "tune":
                await self._settle(appid)
                return
            await self._set(appid, status="skipped", message="Auto-Optimize is off")
            return
        await asyncio.to_thread(patcher.commit, appid, changes, self.backups)
        self._log.info("Optimized %s: %d changes in %d files", appid, len(applied), len(changes))
        capped = self._capped(record)
        if applied:  # new settings need a new measurement
            record["fps"] = {"before": record.get("fps", {}).get("before")}
            if record.get("old_driver") or trigger != "tune":
                record.update(_NO_COMPARISON)
        tunes = 0
        if trigger == "tune":
            tunes = record.get("tunes", 0) + 1
            if not applied:  # asking again after the next session would bring nothing new
                tunes = tunes - 1 if capped else MAX_TUNES  # without the limit, a play test can still show something new
                record["test"] = f"{record.get('test', '').partition(' AutoOpt ')[0]} AutoOpt found nothing better to change.".strip()
            toast = f"{game.name}: settings corrected after your play test" if applied else ""
            applied = _merge(record.get("changes") or [], applied)
        else:
            toast = f"Auto-Optimized {game.name} (Max Visuals + FPS)" if applied else f"{game.name} is already optimal"
            record["test"], record["capped"], record["clock"] = "", False, None
            if (record.get("upgrade") or {}).get("mode") not in ("kept", "chosen"):
                record["upgrade"] = {}  # with other settings, it gets another chance
        await self._set(
            appid,
            toast=toast,
            status="optimized",
            message="",
            advice=[],
            predicted=_predicted(plan, sources),
            tunes=tunes,
            summary=plan["summary"],
            sources=sources,
            sources_cited=cited,
            changes=applied,
            driver=self._driver(record, plan, trigger),
            tuned=bool(applied) or self._tuned(record),
            rejected=len(rejected),
            own_framegen=own_framegen,
            fitted=clarity.in_use({"stack": stack, "own_framegen": own_framegen}),
            buildid=game.buildid,
            time=patcher.now(),
            rolled_back=False,
            failures=0,
            attempts=0,
            retry_at=0,
        )

    async def _ask(self, game: detector.Game, context: patcher.Context, files: list[str], system: str, schema: dict, parse, notes: list[str]):
        """Research and ask the AI. Returns its parsed answer, the sites used, and whether those are proven."""
        settings = self.settings
        native = settings.google_search()

        async def ask() -> tuple[list[search.Result], str, ai_client.Answer]:
            results = await self._research(game, native) if settings.web_search else []
            await self._set(game.appid, message="Asking the AI")
            request = prompt.build(game, self.hardware, context, files, results, native, notes)
            return results, request, await ai_client.complete(settings, system, request, schema=schema, search=native)

        try:
            results, request, answer = await ask()
        except ai_client.SearchUnavailable:
            self._log.info("Google Search is not available for this key, using free sources")
            native = False
            results, request, answer = await ask()
        try:
            plan = parse(answer.text)
        except patcher.PlanError as error:
            self._log.info("Asking again, first answer was unusable: %s", error)
            request += f"\n\nYour previous answer was rejected: {error}. Return only the JSON object."
            answer = await ai_client.complete(settings, system, request, schema=schema, search=native)
            plan = parse(answer.text)
        if native:
            sources = answer.sources or (plan["sources"] if answer.searched else [])
        else:
            found = {result.domain for result in results}
            sources = [s for s in dict.fromkeys(map(search.domain_of, plan["sources"])) if s in found]
        return plan, sources[:8], bool(answer.sources) or not native

    async def _advise(self, game: detector.Game, context: patcher.Context, scan: detector.Scan, trigger: str, notes: list[str]) -> None:
        """Nothing can be edited: look up which settings to choose in the game's own menu."""
        appid, record = game.appid, self.store.games[game.appid]
        reason = f"AutoOpt cannot edit {scan.unreadable[0][:60]}. " if scan.unreadable else ""
        message = f"{reason}Choose these settings in the game's own graphics menu."
        new = not scan.played and not record.get("ran")
        if new and not record.get("picked"):
            await self._set(
                appid, status="no_config",
                message="Start the game once, then close it. AutoOpt continues by itself. For a prediction right now, press Optimize Now.",
            )
            return
        if new:
            message = (
                "Not started yet, so there are no settings files to edit. Use these in the game's graphics menu for now. After "
                "your first session, AutoOpt looks for the files and edits them by itself."
            )
        if record.get("advice") and trigger not in ("manual", "tune"):
            await self._set(appid, status="advice", message=message)
            return
        if not self.settings.ready():
            await self._set(appid, status="needs_key", message="Add an AI API key to optimize this game")
            return
        plan, sources, cited = await self._ask(
            game, context, [], prompt.ADVICE_SYSTEM, patcher.ADVICE_SCHEMA, patcher.parse_advice, notes
        )
        advice = []
        for item in plan["settings"]:
            try:
                patcher.check(item["key"], "", item["new"], context)
                advice.append(item)
            except patcher.Reject as error:
                self._log.info("Rejected advice %s: %s", item["key"], error)
        common = {"failures": 0, "attempts": 0, "retry_at": 0, "time": patcher.now()}
        if trigger == "tune":
            common |= {"tunes": record.get("tunes", 0) + 1, "unused": True}
            advice = advice or record["advice"]
        else:
            common |= {"tunes": 0, "test": "", "unused": False, "capped": False}
        if not advice:
            await self._set(
                appid, status="no_config", summary="", sources=[], **common,
                message=f"{reason or 'No settings file found. '}No reliable recommendations found online either.",
            )
            return
        await self._set(
            appid, toast=f"{game.name}: recommended settings are ready", status="advice", message=message, advice=advice,
            fitted=clarity.in_use({"stack": context.stack}),
            driver=self._driver(record, plan, trigger),
            predicted=_predicted(plan, sources), changes=[], summary=plan["summary"], sources=sources, sources_cited=cited, **common,
        )

    def _goal(self, record: dict, multiplier: int) -> tuple[int, int]:
        """More real frames if the player sees warped edges: that is what helps most against them."""
        return fps.goal(self.hardware, multiplier, fps.CLEAN_FPS if record.get("artifact") == clarity.WARPING else fps.REAL_FPS)

    def _notes(self, appid: str, scan: detector.Scan, context: patcher.Context) -> list[str]:
        """What this machine knows: the goal, the game's files, and how games really ran here."""
        record = self.store.games[appid]
        wanted, top = self._goal(record, 1)
        notes = [prompt.goal(wanted, top, self.hardware)]
        if scan.engine or scan.features:
            files = f"engine: {scan.engine or 'unknown'}, built-in upscalers: {', '.join(sorted(scan.features)) or 'none found'}"
            notes.append(f"FOUND IN THE GAME'S FILES: {files}")
        if record.get("artifact") in clarity.IN_GAME:
            notes.append(prompt.complaint(record["artifact"], context))
        if record.get("pace"):
            notes.append(prompt.paced(context))
        if options := self._options(appid):
            notes.append(prompt.driver_options(options))
        meter = self._meter(record)
        if meter.seconds >= fps.MIN_SECONDS and (multiplier := self._multiplier(record)):
            meter = meter.real(multiplier)
            wanted, top = self._goal(record, multiplier)
            verdict = fps.judge(meter, wanted, top)
            if multiplier > 1 and verdict in ("fast", "capped"):
                verdict = "good"  # spare speed belongs to the frame generator
            notes.append(prompt.play_test(meter, verdict, record, multiplier, wanted))
        others = []
        for other in sorted(self.store.games.values(), key=lambda item: item.get("time") or 0, reverse=True):
            meter = self._meter(other)
            if other is not record and meter.seconds >= fps.MIN_SECONDS and not self._generated(other):
                others.append(f"- {other.get('name')}{f' ({engine})' if (engine := other.get('engine')) else ''}: {meter}")
        if others:
            notes.append("OTHER GAMES MEASURED ON THIS MACHINE:\n" + "\n".join(others[:8]))
        return notes

    async def _research(self, game: detector.Game, native: bool) -> list[search.Result]:
        """Everything, or only what Steam knows if the AI searches the web by itself."""
        settings, appid = self.settings, "" if game.shortcut else game.appid
        await self._set(game.appid, message="Searching the web")
        if native:
            results, notes = await search.facts(game.name, appid)
        else:
            results, notes = await search.research(
                game.name, appid, settings.search_provider, settings.search_keys, search.device(self.hardware),
                smooth=bool(self.store.games[game.appid].get("pace")),
            )
        for note in notes:
            self._log.info("Search: %s", settings.redact(note))
        return results

    # ------------------------------------------------------------ the game's own menu

    async def menu_start(self, appid: str) -> dict:
        """Let the AI choose the recommended settings in the menu of the running game."""

        def no(message: str) -> dict:
            return {"ok": False, "message": message}

        game, record = self.installed.get(appid), self.store.games.get(appid, {})
        if not game or not record.get("advice"):
            return no("Press Optimize Now first")
        if not self.settings.ready():
            return no("Add an AI API key first")
        if not await self._in_use(appid):
            return no("Start the game, wait for its main menu, then press this again.")
        scan = await asyncio.to_thread(detector.scan_game, game, self.steam, self.home)
        if scan.anticheat:
            return no("This game has anti-cheat, which could mistake this for a cheat. Please choose the settings yourself.")
        if self._menu:
            return no("The AI is already using a game's menu")
        self._menu = appid, asyncio.create_task(self._use_menu(game, record["advice"]))
        return {"ok": True, "message": "Close the Steam menu and let go of the controls. Open it again to stop."}

    async def menu_stop(self) -> None:
        if self._menu:
            task = self._menu[1]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _use_menu(self, game: detector.Game, goals: list[dict]) -> None:
        appid, run, problem = game.appid, menu.Run(goals), "Stopped."

        async def report(text: str) -> None:
            await self._set(appid, menu={"running": True, "message": text, "changes": run.changes, "left": []})

        try:
            await self._stop_measuring(appid)  # this session still belongs to the old settings
            await report("Waiting for the game to be in front")
            async with screen.Screen(appid) as view:
                problem = await run.play(self.settings, view, game.name, report, self._log)
        except asyncio.CancelledError:
            pass  # stopped by the player or by Decky; what was done so far is still recorded
        except screen.NotInFront:
            problem = "Stopped, because the game was no longer in front."
        except (screen.Unavailable, ai_client.AIError, patcher.PlanError) as error:
            problem = self.settings.redact(str(error))
        except Exception as error:
            self._log.error("Menu of %s: %s", appid, self.settings.redact(repr(error)))
            problem = "Unexpected error, see the plugin log"
        finally:
            self._menu = None
        if run.unread:
            problem += " The last key press may have changed a setting, so check the game's graphics menu."
        changes, record = run.changes, self.store.games[appid]
        count = f"{len(changes)} setting{'' if len(changes) == 1 else 's'} changed"
        if changes and not run.confirmed:
            count += " on screen, but check in the game that they were saved"
        self._log.info("Menu of %s: %s, not set: %s. %s", appid, count, ", ".join(run.left) or "none", problem)
        if changes:  # new settings need a new measurement
            record.update(tuned=True, unused=False, fps={"before": record.get("fps", {}).get("before")}, **_NO_COMPARISON)
        await self._set(
            appid, toast=f"{game.name}: {count}. {problem}".strip(),
            menu={"running": False, "message": f"{count}. {problem}".strip(), "changes": changes, "left": run.left},
        )

    # ------------------------------------------------------------ measuring

    @staticmethod
    def _tuned(record: dict) -> bool:
        """Are changes from this plugin in the game's files right now?"""
        return bool(record.get("tuned", record.get("changes")))

    def _meter(self, record: dict) -> fps.Meter:
        """How the game ran with the settings it has now."""
        return fps.Meter((record.get("fps") or {}).get("after" if self._tuned(record) else "before"))

    async def _after_play(self, appid: str) -> None:
        """A play test is over: tell the result, and correct the settings if they missed the goal."""
        record = self.store.games.get(appid, {})
        tuned = self._tuned(record)
        if not tuned or record.get("status") not in ("optimized", "advice"):
            return
        await self._check_picture(appid, record)
        multiplier = self._multiplier(record)
        if not multiplier:
            return
        advice = record["status"] == "advice"
        if advice and record.get("unused"):
            return  # the last correction is not in the game's menu yet, so this says nothing new
        meter, (wanted, top) = self._meter(record).real(multiplier), self._goal(record, multiplier)
        verdict, tunes = fps.judge(meter, wanted, top), record.get("tunes", 0)
        if verdict in ("slow", "cpu") and record.get("pace") and self._meter(record).average >= 0.9 * record.get("limit", 0) > 0:
            return  # as fast as the player's own limit lets it be, so plainer graphics would gain nothing
        if verdict and await self._try_upgrade(appid, record, meter, wanted, verdict):
            return
        if multiplier > 1 and verdict == "fast":
            verdict = "good"  # spare speed belongs to the frame generator
        if not verdict or verdict == "capped" and (multiplier > 1 or record.get("pace")):  # even on purpose, not by a limit
            return
        average = f"Play test: {meter.average:.0f} {'real ' if multiplier > 1 else ''}FPS on average, the goal is {wanted}{f' to {top}' if top > wanted else ''}."
        allowed = MAX_TUNES - (verdict == "fast")  # the last correction is kept for a game that is too slow
        more = self.settings.ready() and tunes < allowed and self._wanted(appid, "tune")
        if verdict == "capped":
            average += " A frame limit holds it there. Also check Frame Limit in the Performance tab of the Steam menu."
            more = more and not record.get("capped")  # a limit outside the game's settings stays, so ask only once
        do = {"fast": "raises some settings", "capped": "removes limits in the game's settings"}
        do = "looks for better settings to choose in the menu" if advice else do.get(verdict, "lowers some settings")
        text = "This is the best AutoOpt could find." if verdict in ("slow", "cpu") else "" if verdict == "capped" else "Goal reached."
        if more and verdict != "good":
            text = f"{'There is room for better graphics, so ' if verdict == 'fast' else ''}AutoOpt {do}."
        await self._set(appid, test=f"{average} {text}".strip())
        if more and verdict != "good":
            if verdict == "capped":
                record["capped"] = True
            await self.enqueue(appid, "tune")

    def _stack(self, game: detector.Game, scan: detector.Scan) -> list[dict]:
        """The tools at work in this game, and the one only the player knows about."""
        stack = detector.detect_stack(self.home, self.decky_home, self.steam, game, scan)
        record = self.store.games.get(game.appid, {})
        if mako := next((item for item in stack if item["id"] == "mako"), None):
            saved = {key: value for key, value in mako.items() if key != "evidence"}
            if live := self._live.pop(game.appid, None):
                record["mako"] = {"saved": saved, "live": live}
            if (seen := record.get("mako") or {}).get("saved") == saved:  # until its settings are changed again
                mako.update(seen["live"], active=True)
        multiplier = record.get("framegen", 0)
        if multiplier > 1 and not clarity.generators(stack) and not _own_framegen(scan):
            stack.append({
                "id": "other", "name": "Another frame generator", "active": True, "evidence": ["chosen by the player"],
                "frame_gen": True, "upscaler": False, "fg_input": "",
            })
        return stack

    async def set_framegen(self, appid: str, multiplier: int) -> dict:
        """The player tells how many frames are shown per real one. 0: AutoOpt finds out, 1: none are generated."""
        record = self.store.games.get(appid)
        if record is None or multiplier not in range(7):
            return {"ok": False, "message": "Optimize this game first"}
        if multiplier != record.get("framegen", 0):  # frames counted in two different ways cannot be compared
            record.setdefault("fitted", clarity.in_use(record))
            await self._set(appid, framegen=multiplier, fps={}, test="", **_NO_COMPARISON)
            await self._check_picture(appid, record)
        return {"ok": True, "message": "Saved. The next play test counts real frames this way."}

    async def set_artifact(self, appid: str, kind: int) -> dict:
        """The player tells what looks wrong. 0: nothing. What AutoOpt can do about it happens at once, the rest becomes a tip."""
        record = self.store.games.get(appid)
        if record is None or kind not in range(clarity.SPECKLES + 1):
            return {"ok": False, "message": "Optimize this game first"}
        old = record.get("artifact", 0)
        if kind == old:
            return {"ok": True, "message": "Saved."}
        changed = clarity.SPECKLES in (old, kind) and self._speckle_env({**record, "artifact": clarity.SPECKLES})
        await self._set(appid, artifact=kind, **({"fps": {}, "test": "", **_NO_COMPARISON} if changed else {}))  # other driver options, other FPS
        await self._check_picture(appid, record)
        if kind in clarity.IN_GAME and record.get("status") in ("optimized", "advice") and self.settings.ready():
            if await self.enqueue(appid, "manual"):
                return {"ok": True, "message": "Saved. AutoOpt now looks for settings against this. Tips, if any, are under Cleaner picture."}
        if not kind:
            return {"ok": True, "message": "Saved. Changes in the game's settings stay until you optimize it again."}
        if kind in clarity.IN_GAME:
            return {"ok": True, "message": "Saved. AutoOpt uses it the next time it optimizes this game."}
        return {"ok": True, "message": "Saved. See Cleaner picture for what to do."}

    async def _check_picture(self, appid: str, record: dict) -> None:
        """Tips against ghosting and artifacts. Frame generators are set up in their own plugins, so look again after every session."""
        if game := self.installed.get(appid):
            old = self._multiplier(record)
            scan = await asyncio.to_thread(detector.scan_game, game, self.steam, self.home)
            stack = await asyncio.to_thread(self._stack, game, scan)
            record.setdefault("fitted", clarity.in_use(record))  # optimized by an older version
            record["upgradable"] = self._upgradable(game, scan, stack)
            record["has_framegen"] = bool(scan.features & {"FSR frame generation", "XeSS frame generation"})  # these run on any graphics card
            seen = bool(record.get("seen_framegen")) and not clarity.generators(stack)  # OptiScaler uses the same libraries
            record.update(stack=stack, own_framegen=seen or await asyncio.to_thread(_own_framegen, scan))
            if self._multiplier(record) != old:  # frames counted in two different ways cannot be compared
                record.update(fps={}, test="", **_NO_COMPARISON)
        multiplier = self._multiplier(record)
        screen = self.hardware.get("refresh_hz") or 60
        asked, done = self._speckle_env(record), record.get("driver_set") or {}
        kept = set(asked) & set(done.get("asked", [])) - set(done.get("added", []))
        tips = clarity.remedies(record, multiplier, "kept" if kept else "on" if asked else "")
        await self._set(appid, picture=tips + clarity.notes(record, multiplier, self._meter(record).real(multiplier), screen))

    def _capped(self, record: dict) -> bool:
        return not record.get("pace") and fps.judge(self._meter(record), *fps.goal(self.hardware)) == "capped"

    async def watch_fps(self) -> None:
        running = await asyncio.to_thread(detector.running_games)
        await self._fit_screen(running)
        await self._give_back()
        for appid in self._meters.keys() - running:
            await self._stop_measuring(appid)
            await self._check_start(appid)
            await self._pair(appid)
            await self._after_play(appid)
        load = await asyncio.to_thread(detector.gpu_busy) if self._meters else None
        for appid, (_, matcher) in self._pacing.items():
            # For the verdict after the game, when Steam may show another profile's limit.
            self.store.games[appid]["limit"] = 0 if matcher.by == pace.GAME else matcher.chosen
        for _, meter, _ in self._meters.values():
            meter.add_load(load)
        for appid, (_, meter, _) in self._meters.items():
            if meter.frames:
                self._seen.setdefault(appid, []).append(await asyncio.to_thread(detector.generator, appid))
                if told := (await self._told_now(appid))[1]:
                    self._logs[appid][2].append(told)
            if meter.frames and (live := await asyncio.to_thread(detector.mako_live, self.home, appid)):
                if self._live.setdefault(appid, live) != live:
                    self._live[appid] = {**live, "frame_gen": True, "multiplier": 0}  # changed while playing: no single number fits
        if len(self._meters) == 1:
            await self._tune_clock(next(iter(self._meters)))
        in_menu = {self._menu[0]} if self._menu else set()
        for appid in (running & self.installed.keys()) - self._meters.keys() - in_menu:
            record = self.store.games.get(appid, {})
            phase = "after" if self._tuned(record) else "before"
            if phase == "after" and self._capped(record):
                record["fps"].pop("after")  # says nothing about the settings, so the limit may be gone now: measure again
            done = fps.Meter(record.get("fps", {}).get(phase)).seconds
            meter = drivers.SplitMeter()
            self._live.pop(appid, None)
            self._seen.pop(appid, None)
            self._logs.pop(appid, None)
            task = asyncio.create_task(fps.measure(appid, meter, fps.MAX_SECONDS - done))
            self._meters[appid] = task, meter, phase
            self._mark_start(appid)

    async def _stop_measuring(self, appid: str) -> None:
        if appid not in self._meters:
            return
        task, meter, phase = self._meters.pop(appid)
        task.cancel()
        if self._clocked == appid:
            self._clocked = ""
        await self.release_clock()
        problem = (await asyncio.gather(task, return_exceptions=True))[0]
        if isinstance(problem, fps.Unavailable):
            self._fps_problem = str(problem)
            self._log.info("FPS of %s not measured: %s", appid, problem)
        elif isinstance(problem, Exception):
            self._log.warning("FPS of %s not measured: %r", appid, problem)
        upgrade = self.store.games.get(appid, {}).get("upgrade")
        if upgrade and upgrade.get("started") and (meter.frames or isinstance(problem, Exception)):
            upgrade["seen"] = True  # it got past its start, or that cannot be told here
        if not meter.frames:
            return
        self._fps_problem = ""
        game = self.installed.get(appid)
        record = self.store.games.setdefault(appid, {"appid": appid, "name": game.name if game else appid, "status": "new"})
        if seen := self._seen.pop(appid, []):  # most of the time counts, not one visit to the game's menu
            record["seen_framegen"] = max(set(seen), key=seen.count)
        told = self._logs.pop(appid, ([], [], []))[2]
        record["anr"] = max(set(told), key=told.count) if told else 0
        if record.get("warmup"):  # a new driver builds its shaders again, so this session says nothing about the settings
            if meter.seconds >= fps.MIN_SECONDS:
                await self._set(appid, warmup=False)
            return
        old = fps.report(record.get("fps", {})) or {}
        total = fps.Meter(record.get("fps", {}).get(phase))
        total.merge(meter)
        await self._set(appid, fps={**record.get("fps", {}), phase: total.saved()}, **self._compare_drivers(record, total))
        self._log.info("FPS of %s %s: %.1f average, %.1f low, %d s", appid, phase, meter.average, meter.low, meter.seconds)
        new = self._public(record)["fps"]
        if new["verdict"] and not old.get("verdict"):
            await self._notify(
                record, f"{record['name']}: {new['before']['average']} → {new['after']['average']} FPS after optimizing"
            )

    async def _told_now(self, appid: str) -> tuple[str, int]:
        """Who makes frames in this game, and the shown frames per real one, if it is a tool that tells it in its log. Otherwise 0."""
        if appid not in self._logs:  # once per session, because it looks through the game's folder
            game = self.installed.get(appid)
            scan = await asyncio.to_thread(detector.scan_game, game, self.steam, self.home) if game else detector.Scan()
            self._logs[appid] = detector.anr_folders(scan), detector.helixsr_folders(scan), []
        anr, helixsr, _ = self._logs[appid]
        found = {
            "Apex Neural Rendering": await asyncio.to_thread(detector.anr_live, anr),
            "HelixSR": await asyncio.to_thread(detector.helixsr_live, helixsr),
        }
        name = max(found, key=found.get)
        return name, found[name]

    @staticmethod
    def _told(record: dict) -> int:
        """The same for the last session. Nothing if another tool adds frames on top, because those do not know about it."""
        return 0 if clarity.adders(record.get("stack", [])) else record.get("anr", 0)

    @classmethod
    def _generated(cls, record: dict) -> bool:
        """Does a frame generator add to the measured FPS?"""
        if chosen := record.get("framegen") or cls._told(record):
            return chosen > 1
        return bool(clarity.generators(record.get("stack", []))) or record.get("own_framegen", False) or any(
            _FRAME_GEN.search(change["key"]) and str(change["new"]).strip().lower() not in _OFF
            for change in record.get("changes", [])
        )

    @classmethod
    def _multiplier(cls, record: dict) -> int:
        """Shown frames per real frame. 1: nothing is generated, 0: unknown."""
        if chosen := record.get("framegen") or cls._told(record):
            return chosen
        if not cls._generated(record):
            return 1
        tools = clarity.generators(record.get("stack", []))
        if tools:
            alone = len(tools) == 1 and not record.get("own_framegen")
            return tools[0].get("multiplier", 0) if alone else 0  # one that replaces the game's leaves the number to the game
        return 2  # FSR, DLSS and XeSS double the frames unless the player asks for more

    @classmethod
    def _public(cls, record: dict) -> dict:
        """The record for the UI: the FPS verdict instead of the raw histogram."""
        if not record.get("fps"):
            return record
        return {**record, "fps": fps.report(record["fps"], cls._generated(record))}

    # ------------------------------------------------------------ graphics driver

    def _check_drivers(self) -> None:
        """A system update may have brought another graphics driver. What was measured with the old one is no longer true."""
        saved, new, name = self.store.drivers, self.hardware["drivers"], drivers.system()
        if not new or (saved.get("versions"), saved.get("system")) == (new, name):
            return
        self.store.drivers = {**saved, "versions": new, "system": name}
        what = drivers.compare(saved.get("versions") or new, new)
        if what:
            before = saved.get("system")
            update = f"{before} → {name}: " if before and before != name else ""
            self._log.info("Graphics driver changed: %s%s", update, what)
            self.store.drivers.update(change=f"{update}{what}", time=patcher.now(), told=False)
            for record in self.store.games.values():
                if record.get("fps") or record.get("clock"):
                    self._measure_again(record)
        self.store.save()

    def _measure_again(self, record: dict) -> None:
        meter = self._meter(record)
        if meter.seconds >= fps.MIN_SECONDS:
            record["old_driver"] = {"average": meter.average, "high": self._high(record), "tuned": self._tuned(record)}
        # The FPS before optimizing go too: next to the new ones, they would credit the driver's part to the settings.
        if record.get("upgrade"):
            record["upgrade"].pop("fps", None)
        record.update(fps={}, clock=None, warmup=True, driver_test=_NEW_DRIVER, tunes=min(record.get("tunes", 0), MAX_TUNES - 2))

    def _compare_drivers(self, record: dict, meter: fps.Meter) -> dict:
        """The same game with the same settings, before and after the driver changed."""
        old = record.get("old_driver")
        if meter.seconds < fps.MIN_SECONDS:
            return {}
        if not old:
            return {"driver_test": ""} if record.get("driver_test") == _NEW_DRIVER else {}  # there was nothing to compare with
        if (old["high"], old["tuned"]) != (self._high(record), self._tuned(record)):
            return _NO_COMPARISON
        return {"old_driver": None, "driver_test": f"New graphics driver: {old['average']:.0f} FPS before it, {meter.average:.0f} now."}

    @staticmethod
    def _high(record: dict) -> bool:
        return (record.get("clock") or {}).get("mode") == "high"

    async def driver_news(self) -> str:
        """Told once, as soon as the UI is there."""
        await self._drivers_checked.wait()
        if self.store.drivers.get("told", True):
            return ""
        self.store.drivers["told"] = True
        self.store.save()
        return f"Graphics driver changed. {self.store.drivers['change']}. AutoOpt measures your games again."

    def _options(self, appid: str) -> list[str]:
        """Driver options the AI may choose. Only for games whose launch options belong to the game alone."""
        game = self.installed.get(appid)
        return drivers.available(self.hardware) if self.settings.driver and game and not game.shortcut else []

    def _driver(self, record: dict, plan: dict, trigger: str) -> list[dict]:
        chosen = drivers.choose(plan, self._options(record["appid"]))
        if trigger != "tune":
            return chosen
        old = record.get("driver") or []  # a correction may add options, but does not take back earlier ones
        return old + [item for item in chosen if item["env"] not in {other["env"] for other in old}]

    @classmethod
    def _driver_changed(cls, record: dict) -> bool:
        return bool(record.get("driver")) or cls._high(record) or cls._upgraded(record) or record.get("artifact") == clarity.SPECKLES or bool(record.get("pace")) or record.get("upgrade_choice") == OFF

    def _usable(self) -> set[str]:
        """Options the current driver knows. The others wait in the record, in case that driver comes back."""
        return {drivers.OPTIONS[name]["env"] for name in drivers.available(self.hardware)} if self.settings.driver else set()

    def _driver_env(self, appid: str) -> list[str]:
        usable, record = self._usable(), self.store.games[appid]
        return [item["env"] for item in record.get("driver") or [] if item["env"] in usable] + self._upgrade_env(record) + self._speckle_env(record) + self._pace_env(record)

    def driver_jobs(self) -> list[str]:
        """Games whose launch options in Steam do not match the choice yet."""
        if not self.hardware.get("drivers"):
            return []  # not looked up yet, so nothing is known to be wrong
        return [
            appid for appid, record in self.store.games.items()
            if self._driver_env(appid) != (record.get("driver_set") or {}).get("asked", [])
        ]

    def _new_options(self, appid: str, current: str) -> tuple[str, dict]:
        asked, old = self._driver_env(appid), self.store.games[appid].get("driver_set") or {}
        if "next" in old and current.strip() == old["text"].strip():
            old = old["next"]  # Steam took the last change, but was closed before it was confirmed
        clean = drivers.remove(current, old.get("added", []), old.get("bare", False))
        value, added = drivers.add(clean, asked)
        return value, {"asked": asked, "added": added, "bare": bool(added) and "%command%" not in clean}

    def driver_options(self, appid: str, current: str) -> str:
        """What the launch options should become. The frontend writes them, because only Steam's UI can."""
        value, state = self._new_options(appid, current)
        # Remembered before Steam gets the text: whatever happens next, the options can be found and removed again.
        old = self.store.games[appid].get("driver_set") or {}
        self.store.games[appid]["driver_set"] = {**old, "next": state, "text": value}
        self.store.save()
        return value

    async def driver_written(self, appid: str, current: str) -> None:
        """``current`` was read back from Steam. If it is not the new text, the job stays open."""
        saved = self.store.games[appid].get("driver_set") or {}
        if "next" not in saved or current.strip() != saved["text"].strip():
            self._log.warning("Launch options of %s: Steam did not take the change", appid)
            return
        state = saved["next"]
        skipped = len(state["asked"]) - len(state["added"])
        self._log.info("Launch options of %s: %d driver options set, %d left to the player", appid, len(state["added"]), skipped)
        await self._set(appid, driver_set=state)

    # ------------------------------------------------------------ Apex Neural Rendering together with MAKO

    async def game_starting(self, appid: str) -> None:
        """Steam is about to start the game: the last moment to set up what was installed since."""
        if appid not in self.installed:
            await self._refresh()
        await self._pair(appid, starting=True)

    async def _pair(self, appid: str, starting: bool = False, toast: bool = True) -> None:
        """With both in a game, ANR keeps the picture and MAKO makes the frames. Without MAKO, ANR makes them again."""
        game = self.installed.get(appid)
        if not game or not game.install_dir:
            return
        async with self._pairing:
            if not starting and await self._in_use(appid):
                return
            before = self.store.games.get(appid, {})
            paired, changed = await asyncio.to_thread(self._share_work, game, before)
            if paired == (before.get("paired") or []):
                return
            record = self.store.games.setdefault(appid, {"appid": appid, "name": game.name, "status": "new"})
            what = "Apex Neural Rendering keeps the picture, and MAKO makes the frames" if paired else "Apex Neural Rendering makes the frames again"
            if changed:  # otherwise ANR is gone, and there was nothing to give back
                self._log.info("%s: %s", appid, what)
            await self._set(appid, toast=f"{game.name}: {what}" if toast and changed else "", paired=paired, library=str(game.library))
        if record.get("status") in ("optimized", "advice"):
            await self._check_picture(appid, record)

    def _share_work(self, game: detector.Game, record: dict) -> tuple[list[dict], bool]:
        """What is switched off in ANR's settings afterwards, with the values to go back to, and if a file was changed."""
        changed = False
        saved = {(item["file"], item["key"]): item for item in record.get("paired") or []}
        if not saved and not any((self.home / path).exists() for path in (".config/mako-render", ".local/bin/mako-run")):
            return [], False
        scan = detector.scan_game(game, self.steam, self.home)
        active = {item["id"]: item for item in detector.detect_stack(self.home, self.decky_home, self.steam, game, scan) if item["active"]}
        if record.get("pair", True) and active.get("mako", {}).get("frame_gen") and pairing.makes_picture(active):
            for switch in pairing.switches(scan):
                item = {"file": str(switch.path.relative_to(game.install_dir)), "section": switch.section, "key": switch.key, "old": switch.old, "new": switch.new}
                try:
                    if pairing.write(game.install_dir, switch.path, switch.section, switch.key, switch.old, switch.new):
                        saved[item["file"], item["key"]] = item
                        changed = True
                except OSError as error:
                    self._log.warning("Frame generation of ANR stays on in %s: %s", game.appid, error.strerror)
        else:
            for key, item in list(saved.items()):
                try:
                    changed |= pairing.undo(game.install_dir, item)
                    del saved[key]
                except OSError as error:
                    self._log.warning("Frame generation of ANR stays off in %s: %s", game.appid, error.strerror)
        return list(saved.values()), changed

    async def set_pair(self, appid: str, on: bool) -> dict:
        """The player decides who makes the frames in a game with both."""
        if appid not in self.store.games:
            return {"ok": False, "message": "This is not possible"}
        if await self._in_use(appid):
            return {"ok": False, "message": "Close the game first"}
        await self._set(appid, pair=on)
        await self._pair(appid, toast=False)
        if bool(self.store.games[appid].get("paired")) != on:
            return {"ok": False, "message": "Saved, but nothing was changed now. It works as soon as both tools are on for this game and their files can be written."}
        if on:
            return {"ok": True, "message": "Saved. MAKO makes the frames from the next start."}
        return {"ok": True, "message": "Saved. ANR makes its own frames from the next start. Switch MAKO's off for this game."}

    # ------------------------------------------------------------ upscaler upgrade

    def _upgradable(self, game: detector.Game, scan: detector.Scan, stack: list[dict]) -> str:
        if game.shortcut:  # its launch options are not ours to change
            return ""
        return drivers.upgrade_for(scan.features, scan.anticheat, stack, drivers.upgrades(self.hardware))

    @staticmethod
    def _upgraded(record: dict) -> bool:
        choice = record.get("upgrade_choice", AUTO)
        return choice in (ON, LABEL) or choice == AUTO and (record.get("upgrade") or {}).get("mode") in ("new", "kept")

    def _upgrade_env(self, record: dict) -> list[str]:
        kind, game = record.get("upgradable"), self.installed.get(record["appid"])
        if not kind or not self.settings.driver or not game or game.shortcut:
            return []
        if kind not in drivers.upgrades(self.hardware):
            return []
        if not self._upgraded(record):
            off = record.get("upgrade_choice") == OFF or (record.get("upgrade") or {}).get("mode") == "off"
            return drivers.without(kind) if off else []
        upgrade = drivers.UPGRADES[kind]
        return upgrade["env"] + (upgrade["label"] if record.get("upgrade_choice") == LABEL else [])

    def _speckle_env(self, record: dict) -> list[str]:
        game = self.installed.get(record["appid"])
        if record.get("artifact") != clarity.SPECKLES or not self.settings.driver or not game or game.shortcut:
            return []
        return drivers.plain_display(self.hardware)

    def _mark_start(self, appid: str) -> None:
        """Only a session that started with the upgrade says something about it."""
        record = self.store.games.get(appid, {})
        if record.get("upgrade") and self._upgraded(record) and set((record.get("driver_set") or {}).get("added", [])) & set(self._upgrade_env(record)):
            record["upgrade"]["started"] = True

    async def _check_start(self, appid: str) -> None:
        """A game that closes before any gameplay may not start with the upgrade. Better without it than not at all."""
        record = self.store.games.get(appid, {})
        upgrade = record.get("upgrade") or {}
        if not upgrade.get("started") or upgrade.get("seen"):
            return
        text = "Switched off: the game closed right after its start. If you closed it yourself, choose On to try again."
        self._log.info("Upscaler upgrade of %s switched off: no gameplay seen", appid)
        await self._set(
            appid, toast=f"{record.get('name', appid)}: the newer upscaler was switched off, because the game closed right after its start",
            upgrade_choice=AUTO, upgrade={"mode": "off", "text": text}, fps=upgrade.get("fps", record.get("fps", {})),
        )

    async def _try_upgrade(self, appid: str, record: dict, meter: fps.Meter, wanted: int, verdict: str) -> bool:
        """After a play test: try the newer upscaler if there is speed to spare, or judge it. True: measure again first."""
        upgrade, kind = record.get("upgrade") or {}, record.get("upgradable")
        if not kind or record.get("upgrade_choice", AUTO) != AUTO or record.get("rolled_back"):
            return False
        name, menu = drivers.UPGRADES[kind]["name"], drivers.UPGRADES[kind]["menu"]
        if not upgrade:
            room = meter.average * (1 - drivers.UPGRADE_COST) >= wanted
            if meter.average >= 0.9 * wanted and meter.load is not None and meter.load <= fps.IDLE:
                room = True  # the screen or the processor holds the FPS, and the graphics card has time left
            if not room or not self._allowed(record):
                return False
            trial = {"mode": "new", "was": meter.average, "fps": record.get("fps", {})}
            trial["text"] = f"{name} is on for a cleaner picture, and is measured in the next session. Choose {menu} in the game's menu."
            record["upgrade"] = trial
            if not self._upgrade_env(record):  # driver tuning is off
                record["upgrade"] = {}
                return False
            self._log.info("Trying %s in %s", name, appid)
            await self._set(
                appid, toast=f"{record.get('name', appid)}: {name} is on for the next session",
                fps={"before": trial["fps"].get("before")}, **_NO_COMPARISON,
            )
            return True
        if upgrade["mode"] != "new":
            return False
        state, env = record.get("driver_set") or {}, set(drivers.UPGRADES[kind]["env"])
        if env & set(state.get("asked", [])) and not env & set(state.get("added", [])):
            await self._set(appid, upgrade={"mode": "off", "text": "Your own launch options decide about the newer upscaler."})
            return False
        if not upgrade.get("started"):  # Steam did not have it yet in this session
            await self._set(appid, fps={"before": record.get("fps", {}).get("before")})
            return True
        result = f"{upgrade['was']:.0f} FPS before, {meter.average:.0f} with it"
        if verdict in ("slow", "cpu"):
            self._log.info("%s in %s costs too much: %s", name, appid, result)
            await self._set(
                appid, toast=f"{record.get('name', appid)}: {name} cost too much speed and is off again",
                upgrade={"mode": "off", "text": f"{name} is off, because it cost too much speed: {result}."},
                fps=upgrade.get("fps", {}), **_NO_COMPARISON,
            )
            return True
        await self._set(appid, upgrade={"mode": "kept", "seen": True, "text": f"{name} is on: {result}. It works while {menu} is chosen in the game's menu."})
        return False

    async def set_upgrade(self, appid: str, choice: int) -> dict:
        """The player decides about the newer upscaler: AUTO, ON, OFF, or LABEL (on, and it shows its version)."""
        record = self.store.games.get(appid)
        if record is None or choice not in range(4):
            return {"ok": False, "message": "Optimize this game first"}
        if choice in (ON, LABEL) and not record.get("upgradable"):
            return {"ok": False, "message": "This game has no upscaler that can be upgraded"}
        if choice in (ON, LABEL) and not self.settings.driver:
            return {"ok": False, "message": "Switch on Tune Graphics Driver first"}
        old = record.get("upgrade_choice", AUTO)
        if choice == old:
            return {"ok": True, "message": "Saved."}
        upgrade = {}
        if choice in (ON, LABEL):
            kind = drivers.UPGRADES[record["upgradable"]]
            upgrade = {"mode": "chosen", "text": f"{kind['name']} is on because you chose it. It works while {kind['menu']} is chosen in the game's menu."}
        same = {old, choice} == {ON, LABEL}  # only the label comes or goes, so the FPS still count
        await self._set(
            appid, upgrade_choice=choice, upgrade=upgrade, **({} if same else {"fps": {}, "test": "", **_NO_COMPARISON}),
        )
        return {"ok": True, "message": "Saved. It takes effect the next time you start the game."}

    # ------------------------------------------------------------ console smoothness

    def _pace_env(self, record: dict) -> list[str]:
        """Not needed for it to work. Frame generators want V-Sync left alone."""
        game = self.installed.get(record["appid"])
        ours = record.get("pace") and self.settings.driver and game and not game.shortcut and self._multiplier(record) == 1
        return pace.OPTIONS if ours else []

    async def set_pace(self, appid: str, on: bool) -> dict:
        game = self.installed.get(appid)
        if not game:
            return {"ok": False, "message": "This game is not installed"}
        self.store.games.setdefault(appid, {"appid": appid, "name": game.name, "status": "new"})
        await self._set(appid, pace=on)
        await self._fit_screen(await asyncio.to_thread(detector.running_games))
        done = "Your screen now follows this game's FPS while you play." if on else "Your screen is back to its normal refresh rate."
        return {"ok": True, "message": f"Saved. {done}"}

    async def set_pace_by(self, appid: str, by: int) -> dict:
        """What the screen follows: the game and Steam's Frame Limit, or only one of them."""
        if by not in (pace.BOTH, pace.GAME, pace.STEAM) or appid not in self.store.games:
            return {"ok": False, "message": "This is not possible"}
        await self._set(appid, pace_by=by)
        self._tell_pace()
        return {"ok": True, "message": "Saved. It works at once."}

    async def steam_limit(self, fps_: int, limits: bool) -> None:
        """Steam's own setting has changed. Below 0: this Steam version does not tell it."""
        self._steam = (fps_, limits) if 0 <= fps_ < 1000 else None
        self._tell_pace()
        await self._give_back()

    def _tell_pace(self) -> None:
        for appid, (_, matcher) in self._pacing.items():
            matcher.choose(self._steam, self.store.games.get(appid, {}).get("pace_by", pace.BOTH))

    async def _give_back(self) -> None:
        """After a crash, as soon as Steam's setting is known. Again at the next look if it did not work."""
        if self._crashed and self._steam:
            self._crashed = not await self._release()

    async def _release(self) -> bool:
        """Does gamescope have Steam's setting now?"""
        steam = self._steam
        try:
            await pace.release(steam)
        except (fps.Unavailable, OSError):
            return False  # no Game Mode, so the screen is not fitted either
        for _, matcher in self._pacing.values():
            matcher.stale = True  # this was the last request now, not theirs
        return steam is not None and steam == self._steam

    async def _fit_screen(self, running: set[str]) -> None:
        async with self._fitting:
            await self._fit(running)

    async def _fit(self, running: set[str]) -> None:
        """Console Smoothness works while exactly one game runs. Otherwise nobody knows whom the screen should follow."""
        wanted = {appid for appid in running & self.installed.keys() if self.store.games.get(appid, {}).get("pace")} if len(running) == 1 else set()
        for appid, (task, _) in list(self._pacing.items()):
            if appid not in wanted or task.done():
                task.cancel()
                problem = (await asyncio.gather(task, return_exceptions=True))[0]
                del self._pacing[appid]  # only now: until its end it has to hear what Steam's setting is
                if isinstance(problem, Exception):
                    known = isinstance(problem, fps.Unavailable)
                    text = f"{problem}." if known else "SteamOS stopped reporting frames. AutoOpt tries again."
                    if text != self._pace_problem:  # it is tried again every few seconds
                        self._log.info("Console Smoothness of %s: %r", appid, problem)
                    self._pace_problem = text
                self._fitted.unlink(missing_ok=True)
        for appid in wanted - self._pacing.keys():
            self._fitted.touch()
            matcher = pace.Matcher()
            self._pacing[appid] = asyncio.create_task(self._pace(appid, matcher)), matcher
            self._tell_pace()

    async def _pace(self, appid: str, matcher: pace.Matcher) -> None:
        holding = asyncio.create_task(self._hold_limit(appid, matcher))
        try:
            await pace.follow(appid, matcher)
        finally:
            holding.cancel()
            problem = (await asyncio.gather(holding, return_exceptions=True))[0]
            if isinstance(problem, Exception):
                self._log.warning("The graphics clock could not help to hold the limit: %r", problem)
            if self._boosted:
                await self.release_clock()

    async def _hold_limit(self, appid: str, matcher: pace.Matcher) -> None:
        """More clock for the graphics card in scenes that are too heavy for Steam's Frame Limit, and only there."""
        boost, loads = pace.Boost(), deque(maxlen=4)
        while True:
            await asyncio.sleep(HOLD_SECONDS)
            loads.append(await asyncio.to_thread(detector.gpu_busy))
            now = time.monotonic()
            if boost.on and not self._boosted:  # it was given back for another reason
                boost.off(now, helped=False)
            tested = self.store.games.get(appid, {}).get("clock")  # the test over 11 minutes knows better, whatever it found
            load = None if None in loads or tested or self._trial or not self.settings.driver else sum(loads) / len(loads)
            if boost.decide(now, matcher.latest(1000), matcher, load) == self._boosted:
                continue
            if self._boosted:
                await self.release_clock()
            elif await self.clock.level() == "auto" and await self._raise_clock():  # otherwise the player set it by hand
                self._boosted = True
            elif self._held.exists():  # refused. At the next look, the same as if it was given back
                await self.release_clock()

    async def release_screen(self) -> None:
        """Back to the normal refresh rate, also after a crash."""
        async with self._fitting:
            await self._fit(set())
            if self._fitted.exists():
                self._crashed = not await self._release()
                self._fitted.unlink(missing_ok=True)

    async def live(self) -> dict:
        """The running game as it is now, for the panel. This is the proof that Console Smoothness works, or that it does not."""
        running = await asyncio.to_thread(detector.running_games)
        appid = next(iter(sorted(running & self.installed.keys())), "")
        if not appid:
            return {}
        record, meter, problem = self.store.games.get(appid) or {"appid": appid}, fps.Meter(), ""
        try:
            await asyncio.wait_for(fps.measure(appid, meter, LIVE_SECONDS, warmup=False), LIVE_SECONDS + 2)
        except fps.Unavailable as error:
            problem = f"{error}."
        except asyncio.TimeoutError:
            problem = "The game shows no new picture at the moment."
        multiplier, inside = self._multiplier(record), await asyncio.to_thread(detector.generator, appid)
        if inside and multiplier == 1:
            multiplier = 2  # switched on in this session
        stack = record.get("stack", [])
        tool = inside or " + ".join(item["name"] for item in clarity.generators(stack))
        name, told = ("", 0) if inside or clarity.adders(stack) else await self._told_now(appid)
        if told > 1:
            multiplier, tool = told, f"{name}, {told}x"
        elif told:
            multiplier = 1
        speed = f"{meter.average:.0f} FPS" + (f", about {meter.average / multiplier:.0f} of them real" if multiplier > 1 else "") if meter.frames else ""
        title, text = self._live_pace(appid, record)
        if told == 1:
            text = f"{text} {tool} is set up, but adds no frames right now. For more frames, turn frame generation on in the game's menu.".strip() if tool else text
        elif tool:
            text = f"{text} Frame generation found: {tool}.".strip()
        return {
            "name": self.installed[appid].name, "fps": speed or "FPS unknown", "pace": title,
            "text": " ".join(part for part in (text, "" if speed else problem) if part),
        }

    def _live_pace(self, appid: str, record: dict) -> tuple[str, str]:
        if not record.get("pace"):
            return "Off", ""
        if appid not in self._pacing:
            return "Starting", "This takes a few seconds."
        matcher = self._pacing[appid][1]
        if self._pace_problem and not matcher.recent:
            return "Not possible", self._pace_problem
        title, text = matcher.state()
        if self._boosted:
            text += f" The graphics clock is raised for this heavy scene, to get back to {matcher.goal} FPS."
        mako = next((item for item in clarity.generators(record.get("stack", [])) if item["id"] == "mako"), {})
        if mako.get("multiplier") and matcher.goal >= 30 and 0 < matcher.latest(1000) < pace.MISSED * matcher.goal:
            text += f" MAKO can fill such gaps: set its Frame Generation Type to Adaptive and Target FPS to {matcher.goal}."
        return title, text

    async def counter(self) -> dict:
        """Steam says that its FPS counter is on. Is it really drawn? A program of its own does that, and it can crash."""
        for attempt in range(2):
            game_mode, before, _ = await asyncio.to_thread(detector.fps_counter)
            if not game_mode:
                return {"ok": False, "message": "SteamOS shows its FPS counter only in Game Mode."}
            await asyncio.sleep(COUNTER_SECONDS)
            _, after, config = await asyncio.to_thread(detector.fps_counter)
            if before & after:
                if re.search(r"^\s*no_display\s*(=\s*1\s*)?$", config, re.M):
                    return {"ok": False, "hidden": True, "message": "Steam says the counter is on, but did not pass that on to the program that draws it. Restart the device. If it stays like this, update SteamOS and leave the Steam beta."}
                return {"ok": True, "message": ""}
            if attempt == 0:
                self._log.warning("SteamOS's FPS counter is not running: starting it again")
                for action in ("reset-failed", "restart"):
                    await drivers.run("systemctl", "--user", action, "gamescope-mangoapp.service")
        return {"ok": False, "message": "SteamOS's FPS counter (mangoapp) does not start or keeps crashing. Restart the device and update SteamOS. Until then, use Live Check above."}

    async def release_clock(self) -> None:
        """Back to automatic, unless someone else changed it in the meantime."""
        self._trial = None
        for _, meter, _ in self._meters.values():
            meter.sink = None
        async with self._clocking:
            self._boosted = False
            if self._held.exists():
                level = await self.clock.level()
                if not level or level == "high" and not await self.clock.set("auto"):
                    self._log.warning("The graphics clock could not be set back to automatic")
                    return
                self._held.unlink(missing_ok=True)

    async def _raise_clock(self) -> bool:
        async with self._clocking:
            self._held.touch()
            return await self.clock.set("high")

    async def _tune_clock(self, appid: str) -> None:
        """Called every 5 seconds while one game runs: use the clock that was found best, or test it."""
        record = self.store.games.get(appid, {})
        _, meter, phase = self._meters[appid]
        if self._trial:
            await self._try_clock(appid, record, meter)
            return
        if self._boosted:  # for one scene, which says nothing about the whole game
            return
        if not self.settings.driver or self._clocked == appid or phase != "after" or record.get("warmup") or self._generated(record):
            return
        mode = (record.get("clock") or {}).get("mode")
        if not mode:
            wanted, top = fps.goal(self.hardware)
            if meter.seconds < fps.MIN_SECONDS:
                return
            if meter.held or meter.average >= top:  # a frame limit would hide the difference; at the goal it would only cost power
                self._clocked = appid
                return
        self._clocked = appid
        if mode == "auto" or await self.clock.level() != "auto":  # not available here, or the player set it by hand
            return
        if mode == "high":
            if not await self._raise_clock():
                await self.release_clock()
            return
        self._log.info("Testing the graphics clock in %s", appid)
        self._trial = drivers.Trial(meter)

    async def _try_clock(self, appid: str, record: dict, meter: drivers.SplitMeter) -> None:
        trial = self._trial
        if not trial.tick():
            return
        if await self.clock.level() != drivers.ORDER[len(trial.blocks) - 1]:
            self._log.info("Clock test in %s stopped: the clock was changed from outside", appid)
            await self.release_clock()
            return
        if not trial.done:
            if trial.wanted != drivers.ORDER[len(trial.blocks) - 1]:
                if not (await self._raise_clock() if trial.wanted == "high" else await self.clock.set("auto")):
                    await self.release_clock()
            return
        better, auto, high = trial.result(), trial.total("auto"), trial.total("high")
        await self.release_clock()
        if better is None:
            return
        self._log.info("Clock test in %s: %s automatic, %s high", appid, auto, high)
        result = f"{auto.average:.0f} FPS with the automatic clock, {high.average:.0f} with the high one"
        if better:
            await self._raise_clock()
            meter.__init__()  # from here on only the kept clock counts
            meter.merge(high)
            record["fps"] = {"before": record.get("fps", {}).get("before")}
            text = f"Graphics clock kept high while this game runs: {result}. Uses more battery."
        else:
            meter.merge(auto)
            text = f"Graphics clock left on automatic: {result}."
        await self._set(appid, clock={"mode": "high" if better else "auto", "text": text})

    # ------------------------------------------------------------ restore

    async def restore(self, appid: str) -> dict:
        async with self._lock:
            if await self._in_use(appid):
                return {"ok": False, "message": "Close the game first"}
            if appid not in self.installed:
                await self._refresh()
            game = self.installed.get(appid)
            if not game:
                return {"ok": False, "message": "The game is not installed"}
            record = self.store.games.get(appid, {})
            driver, paired = self._driver_changed(record), bool(record.get("paired"))
            if paired:
                record["pair"] = False
                await self._pair(appid, toast=False)
            if not self.backups.files(appid) and not driver and not paired:
                return {"ok": False, "message": "There is no backup for this game"}
            roots = await asyncio.to_thread(detector.config_roots, game, self.steam, self.home)
            restored, problems = await asyncio.to_thread(self.backups.restore, appid, roots)
            for problem in problems:
                self._log.warning("Restore %s: %s", appid, problem)
            self._waiting.pop(appid, None)
            self.store.games.setdefault(appid, {"appid": appid})["rolled_back"] = True  # only a manual run may undo this
            self.store.games[appid].update(driver=[], clock=None, upgrade={}, upgrade_choice=AUTO, artifact=0, pace=False, pace_by=pace.BOTH, **_NO_COMPARISON)
            if problems:
                message = f"Restored {len(restored)} files, {len(problems)} failed. {problems[0]}"
                await self._set(appid, status="error", message=message, retry_at=0)
                return {"ok": False, "message": message}
            await self._set(
                appid, status="restored", message="", changes=[], sources=[], summary="", retry_at=0, tuned=False,
                picked=False, tunes=0, test="", predicted=False, picture=[],
            )
            parts = [f"Restored {len(restored)} original files"] if restored or not (driver or paired) else []
            if driver:
                parts.append("driver settings reset" if parts else "Driver settings reset")
            if paired:
                parts.append(f"{'frame' if parts else 'Frame'} generation given back to Apex Neural Rendering")
            return {"ok": True, "message": " and ".join(parts)}

    # ------------------------------------------------------------ UI state

    def state(self) -> dict:
        games = []
        for appid in self.installed.keys() | self.store.games.keys():
            record = self.store.games.get(appid, {})
            game = self.installed.get(appid)
            if not game and record.get("status") == "uninstalled":
                continue
            games.append(
                {
                    **self._public(record),
                    "appid": appid,
                    "name": game.name if game else record.get("name", appid),
                    "status": record.get("status", "new"),
                    "has_backup": bool(record and (self._driver_changed(record) or record.get("paired") or self.backups.files(appid))),
                    # Say that it is on only if it is.
                    "upgrade": {} if self._upgraded(record) and not (game and self._upgrade_env(record)) else record.get("upgrade") or {},
                    "updated": bool(game and record.get("buildid") and record["buildid"] != game.buildid),
                }
            )
        games.sort(key=lambda item: re.sub(r"^the ", "", item["name"].lower()))
        return {
            "settings": self.settings.public(),
            "default_models": ai_client.current_models(),
            "hardware": self.hardware,
            "drivers": self.store.drivers,
            "driver_env": sorted(self._usable()),
            "cores": cores.report(),
            "games": games,
            "last": self.store.last,
            "busy": self.busy,
            "measuring": [appid for appid, (task, _, _) in self._meters.items() if not task.done()],
            "fps_problem": self._fps_problem,
            "updates": self.updates.public(),
            "settings_dir": str(self.settings_dir),
        }
