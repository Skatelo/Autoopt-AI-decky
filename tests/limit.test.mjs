/** src/limit.ts against Steam's settings as they are in its current client. Run with `pnpm run test:ui`. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const source = readFileSync(new URL("../src/limit.ts", import.meta.url), "utf8");
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Time runs 100 times faster. `fails`: so many calls to the backend fail first. */
function setup(clientSettings, fails = 0) {
  const state = { told: [], errors: [], window: clientSettings === null ? {} : { settingsStore: { clientSettings } } };
  const steamLimit = async (...limit) => {
    if (fails-- > 0) throw new Error("not ready");
    state.told.push(limit);
  };
  const module = { exports: {} };
  vm.runInNewContext(code, {
    module, exports: module.exports, require: () => ({ steamLimit }), window: state.window,
    setInterval: (run, ms) => setInterval(run, ms / 100), clearInterval, console: { error: (...text) => state.errors.push(text) },
  });
  return { ...module.exports, state };
}

const ON = { gamescope_enable_app_target_framerate: true, gamescope_app_target_framerate: 60, gamescope_disable_framelimit: false, gamescope_display_refresh_rate: 50 };

for (const [name, settings, limit] of [
  ["a limit", ON, [60, true]],
  ["Disable Frame Limit, with a refresh rate", { ...ON, gamescope_disable_framelimit: true }, [50, false]],
  ["Disable Frame Limit, without one", { gamescope_enable_app_target_framerate: true, gamescope_disable_framelimit: true }, [0, false]],
  ["never set", { gamescope_enable_app_target_framerate: true }, [0, true]],
  ["switched off as a whole", { ...ON, gamescope_enable_app_target_framerate: false }, [0, false]],
  ["another Steam version", {}, [-1, false]],
  ["no store", null, [-1, false]],
  ["a switch that is no switch", { ...ON, gamescope_enable_app_target_framerate: 1 }, [-1, false]],
  ["not a number", { ...ON, gamescope_app_target_framerate: NaN }, [-1, false]],
  ["below zero", { ...ON, gamescope_app_target_framerate: -5 }, [-1, false]],
  ["far too high", { ...ON, gamescope_app_target_framerate: 2 ** 32 }, [-1, false]],
  ["with decimals", { ...ON, gamescope_app_target_framerate: 59.94 }, [60, true]],
]) {
  test(name, () => assert.deepEqual([...setup(settings).readLimit()], limit));
}

test("tells the backend once at the start and after each change, and stops", async () => {
  const settings = { ...ON };
  const { watchLimit, state } = setup(settings);
  const stop = watchLimit();
  await sleep(60);
  settings.gamescope_app_target_framerate = 40;
  await sleep(60);
  stop();
  settings.gamescope_app_target_framerate = 30;
  await sleep(60);
  assert.deepEqual(state.told, [[60, true], [40, true]]);
});

test("tells that the same number is no limit any more", async () => {
  const settings = { ...ON, gamescope_display_refresh_rate: 60 };
  const { watchLimit, state } = setup(settings);
  const stop = watchLimit();
  await sleep(60);
  settings.gamescope_disable_framelimit = true;
  await sleep(60);
  stop();
  assert.deepEqual(state.told, [[60, true], [60, false]]);
});

test("tries again after an error", async () => {
  const { watchLimit, state } = setup({ ...ON }, 2);
  const stop = watchLimit();
  await sleep(100);
  stop();
  assert.deepEqual(state.told, [[60, true]]);
  assert.equal(state.errors.length, 2);
});
