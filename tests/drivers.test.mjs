/** src/drivers.ts against a fake Steam client. Run with `pnpm run test:ui`. Time runs 50 times faster than in Steam. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const KEEP = "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1";
const source = readFileSync(new URL("../src/drivers.ts", import.meta.url), "utf8");
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** `steam` changes how the fake client behaves, `apps` replaces parts of it. */
function setup({ options = { 1: "-novid" }, steam = "", apps = {} } = {}) {
  const state = { options, writes: [], asked: [], confirmed: [], errors: [], hooks: new Set(), runs: 0, jobs: Object.keys(options) };
  const details = (id) => (steam === "nofield" ? {} : { strLaunchOptions: state.options[id] });
  const Apps = {
    SetAppLaunchOptions(id, value) {
      state.writes.push([id, value]);
      if (steam === "refuse") return;
      setTimeout(() => {
        state.options[id] = value;
        for (const hook of state.hooks) if (hook.id === id) hook.cb(details(id));
      }, 4);
    },
    RegisterForAppDetails(id, cb) {
      if (steam === "throws") throw new Error("gone");
      const hook = { id, cb };
      state.hooks.add(hook);
      if (steam === "sync") cb(details(id));
      else if (steam !== "silent") setTimeout(() => state.hooks.has(hook) && cb(details(id)), 1);
      return { unregister: () => state.hooks.delete(hook) };
    },
    ...apps,
  };
  const api = {
    driverJobs: async () => (state.runs++, [...state.jobs]),
    driverOptions: async (_id, current) => {
      state.asked.push(current);
      return String(current).startsWith(KEEP) ? current : `${KEEP} %command% ${current}`;
    },
    driverWritten: async (id, current) => {
      state.confirmed.push([id, current]);
      if (current.startsWith(KEEP)) state.jobs = state.jobs.filter((job) => job !== id);
    },
  };
  const module = { exports: {} };
  vm.runInNewContext(code, {
    module, exports: module.exports, require: () => api, window: steam === "none" ? {} : { SteamClient: { Apps } },
    setTimeout: (run, ms) => setTimeout(run, ms / 50), clearTimeout, console: { error: (...text) => state.errors.push(text) },
  });
  return { ...module.exports, state };
}

for (const steam of ["", "sync"]) {
  test(`writes, reads back and confirms (${steam || "answers later"})`, async () => {
    const { syncDrivers, state } = setup({ steam });
    syncDrivers();
    await sleep(150);
    assert.deepEqual(state.writes, [[1, `${KEEP} %command% -novid`]]);
    assert.deepEqual(state.confirmed, [["1", `${KEEP} %command% -novid`]]);
    assert.equal(state.hooks.size, 0);
    assert.deepEqual(state.errors, []);
  });
}

for (const steam of ["nofield", "silent", "throws", "none"]) {
  test(`writes nothing when the player's options are unknown (${steam})`, async () => {
    const { syncDrivers, state } = setup({ steam });
    syncDrivers();
    await sleep(300);
    assert.deepEqual(state.asked, []);
    assert.deepEqual(state.writes, []);
    assert.deepEqual(state.confirmed, []);
    assert.deepEqual(state.errors, []);
    assert.equal(state.hooks.size, 0);
  });
}

test("incomplete answers are skipped until the options arrive", async () => {
  const { syncDrivers, state } = setup({
    apps: {
      RegisterForAppDetails(id, cb) {
        const answers = [undefined, {}, { strLaunchOptions: null }, { strLaunchOptions: state.options[id] }];
        const timer = setInterval(() => (answers.length ? cb(answers.shift()) : clearInterval(timer)), 2);
        return { unregister: () => clearInterval(timer) };
      },
    },
  });
  syncDrivers();
  await sleep(300);
  assert.deepEqual(state.asked, ["-novid"]);
  assert.deepEqual(state.errors, []);
});

test("a refused change is reported as it is in Steam, so the job stays open", async () => {
  const { syncDrivers, state } = setup({ steam: "refuse" });
  syncDrivers();
  await sleep(300);
  assert.deepEqual(state.confirmed, [["1", "-novid"]]);
  assert.deepEqual(state.jobs, ["1"]);
});

test("options that are right already are confirmed without a write", async () => {
  const { syncDrivers, state } = setup({ options: { 1: `${KEEP} %command%` } });
  syncDrivers();
  await sleep(100);
  assert.deepEqual(state.writes, []);
  assert.deepEqual(state.confirmed, [["1", `${KEEP} %command%`]]);
});

test("calls during a run cause exactly one more run", async () => {
  const { syncDrivers, state } = setup();
  syncDrivers();
  await sleep(2);
  for (let i = 0; i < 5; i++) syncDrivers();
  await sleep(200);
  assert.equal(state.runs, 2);
  assert.equal(state.writes.length, 1);
});

test("an error does not block the next run", async () => {
  let broken = true;
  const { syncDrivers, state } = setup({ apps: { SetAppLaunchOptions: () => { if (broken) throw new Error("x"); } } });
  syncDrivers();
  await sleep(50);
  assert.equal(state.errors.length, 1);
  broken = false;
  syncDrivers();
  await sleep(300);
  assert.equal(state.confirmed.length, 1);
});
