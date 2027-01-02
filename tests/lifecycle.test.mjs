/** src/lifecycle.ts against a fake Steam client. Run with `pnpm run test:ui`. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const source = readFileSync(new URL("../src/lifecycle.ts", import.meta.url), "utf8");
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
const SHORTCUT = 3000000000; // a non-Steam game
const GAME_ID = ((BigInt(SHORTCUT) << 32n) | 0x2000000n).toString(); // as a launch names it

/** `fails`: the backend does not answer. `broken`: this part of Steam's client throws. */
function setup({ fails = false, broken = "", client } = {}) {
  const state = { calls: [], errors: [], hooks: {} };
  const register = (name) => (cb) => {
    if (name === broken) throw new Error("gone");
    state.hooks[name] = cb;
    return { unregister: () => delete state.hooks[name] };
  };
  const tell = (name) => async (appid) => {
    state.calls.push([name, appid]);
    if (fails) throw new Error("not ready");
  };
  const api = { gameStarting: tell("starting"), launchFinished: tell("finished"), gameClosed: tell("closed") };
  const SteamClient = client ?? {
    Apps: { RegisterForGameActionStart: register("start"), RegisterForGameActionEnd: register("end") },
    GameSessions: { RegisterForAppLifetimeNotifications: register("life") },
  };
  const module = { exports: {} };
  vm.runInNewContext(code, {
    module, exports: module.exports, require: () => api, window: { SteamClient }, console: { error: (...text) => state.errors.push(text) },
  });
  return { stop: module.exports.watchGames(), state };
}

test("the backend hears of a start before the game runs, then of its launch and its end", () => {
  const { state } = setup();
  state.hooks.start(7, "1091500", "LaunchApp");
  assert.deepEqual(state.calls, [["starting", "1091500"]]);
  state.hooks.end(7);
  state.hooks.life({ unAppID: 1091500, bRunning: true });
  state.hooks.life({ unAppID: 1091500, bRunning: false });
  assert.deepEqual(state.calls, [["starting", "1091500"], ["finished", "1091500"], ["closed", "1091500"]]);
});

test("a non-Steam game has the same AppID all the way", () => {
  const { state } = setup();
  state.hooks.start(1, GAME_ID, "LaunchApp");
  state.hooks.end(1);
  state.hooks.life({ unAppID: SHORTCUT - 2 ** 32, bRunning: false });
  assert.deepEqual(state.calls.map(([, appid]) => appid), Array(3).fill(String(SHORTCUT)));
});

test("other things Steam does with a game are no start", () => {
  const { state } = setup();
  state.hooks.start(7, "1091500", "UninstallApps");
  state.hooks.end(7);
  assert.deepEqual(state.calls, []);
});

test("a backend that does not answer is only noted", async () => {
  const { state } = setup({ fails: true });
  state.hooks.start(7, "1091500", "LaunchApp");
  state.hooks.end(7);
  await new Promise(setImmediate);
  assert.deepEqual(state.calls.map(([name]) => name), ["starting", "finished"]);
  assert.equal(state.errors.length, 2);
});

test("one missing part of Steam's client does not take the others along", () => {
  const { state } = setup({ broken: "end" });
  assert.deepEqual(Object.keys(state.hooks), ["start", "life"]);
  assert.equal(state.errors.length, 1);
  setup({ client: {} }).stop();
});

test("nothing is left behind", () => {
  const { stop, state } = setup();
  stop();
  assert.deepEqual(state.hooks, {});
});
