/** src/updates.ts against a fake Decky Loader. Run with `pnpm run test:ui`. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const source = readFileSync(new URL("../src/updates.ts", import.meta.url), "utf8");
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
const MULTI = "Decky MultiFrameGen";
const MAKO = "MAKO - Frame Generation";
const FRAMEGEN = "Decky-Framegen";
const LSFG = "Decky LSFG-VK";
const HELIX = "HelixSR Manager";
const plain = (value) => JSON.parse(JSON.stringify(value));

/** `plugins`: what each method of each plugin answers. A function gets the arguments. */
function setup({ plugins = {}, plan = {}, start = () => "yes", anr = null, offers = [], backend = true, loader = {}, hurry = false } = {}) {
  const state = { asked: [], installs: [], skipped: null, report: null, started: [], toasts: [], timers: [], runs: {}, sent: null };
  const call = async (route, ...args) => {
    if (route === "loader/call_plugin_method") {
      const [plugin, method, ...rest] = args;
      state.asked.push(`${plugin}/${method}`);
      if (/install(_|$)/.test(method) && !method.startsWith("check") && !method.includes("check_")) state.installs.push([method, ...rest]);
      const answer = plugins[plugin]?.[method];
      if (answer === undefined) throw new Error(`no ${method}`);
      return typeof answer === "function" ? answer(...rest) : answer;
    }
    if (route === "utilities/install_plugins") return void (state.sent = plain(args[0]));
    if (route in loader) return loader[route];
    throw new Error(route);
  };
  const api = {
    updatePlan: async (skip, force) => {
      state.skipped = plain(skip);
      state.force = force;
      return { installed: Object.fromEntries(Object.keys(plugins).map((name) => [name, "1.0"])), optiscaler: null, lsfg: false, ...plan };
    },
    updateStart: async (...args) => (state.started.push(args.join(" ")), start(...args)),
    updateAnr: async () => (typeof anr === "function" ? anr() : anr),
    updateReport: async (tools) => ((state.report = plain(tools)), "news"),
    updatePlugins: async () => offers,
  };
  const module = { exports: {} };
  vm.runInNewContext(code, {
    module, exports: module.exports, Promise, Date, Error,
    require: (name) => (name === "@decky/api" ? { toaster: { toast: (toast) => state.toasts.push(toast.body) } } : api),
    window: backend ? { DeckyBackend: { call } } : {},
    console: { error: () => undefined },
    setTimeout: (run, ms) => {
      state.timers.push(ms);
      state.runs[ms] = run;
      return ms === 3000 || hurry ? setImmediate(run) : 0; // the long ones are limits that must not be reached
    },
    clearTimeout: () => undefined,
    setInterval: (run, ms) => (state.timers.push(ms), 1),
    clearInterval: () => undefined,
  });
  const tool = (id) => state.report.find((item) => item.id === id);
  return { ...module.exports, state, tool };
}

const mako = (version, expected, more = {}) => ({
  installed: true, installed_engine_version: version, expected_engine_version: expected, engine_version_known: true, engine_update_required: version !== expected, ...more,
});
const multi = (updates, more = {}) => ({ check_updates: updates, mako_check_mako_installed: { installed: false }, ...more });

test("an old engine is updated by its own plugin", async () => {
  const { syncUpdates, state, tool } = setup({ plugins: { [MAKO]: { check_mako_installed: mako("2.1", "2.2"), install_mako: { success: true } } } });
  assert.equal(await syncUpdates(), "news");
  assert.deepEqual(state.started, ["mako 2.2"]);
  assert.deepEqual([tool("mako").state, tool("mako").version], ["updated", "2.2"]);
  assert.ok(!("install" in tool("mako")));
});

test("what is current, missing or newer is left alone", async () => {
  for (const status of [mako("2.2", "2.2"), { installed: false }, mako("2.3", "2.2")]) {
    const { syncUpdates, state } = setup({ plugins: { [MAKO]: { check_mako_installed: status, install_mako: { success: true } } } });
    await syncUpdates();
    assert.deepEqual(state.installs, []);
  }
});

test("a tool that is not installed is not even listed", async () => {
  const { syncUpdates, state } = setup({
    plugins: { [MAKO]: { check_mako_installed: mako("", "2.2", { installed: false }) }, [HELIX]: { get_helix_state: { active: null, downloaded: true }, list_releases: { releases: [{ tag: "v3" }] } } },
  });
  await syncUpdates();
  assert.deepEqual(state.report, []);
});

test("a MAKO from another installer is only mentioned", async () => {
  const { syncUpdates, state, tool } = setup({ plugins: { [MAKO]: { check_mako_installed: mako("2.1", "2.2", { engine_version_known: false }), install_mako: { success: true } } } });
  await syncUpdates();
  assert.deepEqual(state.installs, []);
  assert.equal(tool("mako").state, "available");
  assert.match(tool("mako").note, /not installed by this plugin/);
});

test("a failure is told with its reason", async () => {
  for (const answer of [{ success: false, error: "disk full" }, () => Promise.reject(new Error("disk full"))]) {
    const { syncUpdates, tool } = setup({ plugins: { [MAKO]: { check_mako_installed: mako("1", "2"), install_mako: answer } } });
    await syncUpdates();
    assert.equal(tool("mako").state, "failed");
    assert.equal(tool("mako").version, "1");
    assert.match(tool("mako").note, /disk full/);
  }
});

test("a game that was started in the meantime, and too many attempts, stop it", async () => {
  for (const [answer, expected] of [["later", "waiting"], ["no", "failed"]]) {
    const { syncUpdates, state, tool } = setup({ start: () => answer, plugins: { [MAKO]: { check_mako_installed: mako("1", "2"), install_mako: { success: true } } } });
    await syncUpdates();
    assert.deepEqual(state.installs, []);
    assert.equal(tool("mako").state, expected);
  }
});

test("OptiScaler keeps the variant the player chose", async () => {
  for (const [variant, expected] of [["int8", ["run_install_fgmod", "int8"]], ["", ["run_install_fgmod"]]]) {
    const { syncUpdates, state, tool } = setup({
      plan: { optiscaler: { version: "0.9.1", latest: "0.9.4", variant } }, plugins: { [FRAMEGEN]: { run_install_fgmod: { status: "success" } } },
    });
    await syncUpdates();
    assert.deepEqual(plain(state.installs), [expected]);
    assert.equal(tool("optiscaler").state, "updated");
  }
});

test("LSFG-VK comes back after its plugin was replaced, but not by itself", async () => {
  const answers = { install_lsfg_vk: { success: true }, check_lsfg_vk_installed: { installed: false } };
  const back = setup({ plan: { lsfg: true }, plugins: { [LSFG]: answers } });
  await back.syncUpdates();
  assert.deepEqual(plain(back.state.installs), [["install_lsfg_vk"]]);
  const none = setup({ plugins: { [LSFG]: answers } });
  await none.syncUpdates();
  assert.deepEqual([none.state.installs, none.state.report], [[], []]);
});

test("MultiFrameGen's tools are installed one after the other, and waited for", async () => {
  const log = [];
  let polls = 0;
  const { syncUpdates, state, tool } = setup({
    plugins: {
      [MULTI]: multi(
        {
          optiscaler: { installed: "0.9.1", available: "0.9.4", update_available: true },
          fsr4injector: { installed: "1", available: "2", update_available: true },
          anrfg: { installed: null, available: "2", update_available: true },
        },
        {
          optiscaler_install: () => (log.push("opti"), { ok: true }),
          optiscaler_status: () => (log.push("poll"), { job: { state: ++polls < 3 ? "running" : "done" } }),
          fsr4_install: () => (log.push("fsr4"), { ok: true }),
          fsr4_status: { job: { state: "failed", error: "no file" } },
        },
      ),
    },
  });
  await syncUpdates();
  assert.deepEqual(log, ["opti", "poll", "poll", "poll", "fsr4"]);
  assert.equal(tool("optiscaler").state, "updated");
  assert.deepEqual([tool("fsr4").state, tool("fsr4").note], ["failed", "no file"]);
  assert.equal(tool("anrfg"), undefined);
  assert.ok(!state.asked.includes(`${MULTI}/anr_install`));
});

test("HelixSR is offered, never started", async () => {
  const releases = [{ tag: "v3.4.1" }, { tag: "v3.10.0", prerelease: true }, { tag: "v3.9.0-beta" }, { tag: "v3.4.0" }];
  const { syncUpdates, state, tool } = setup({
    plugins: {
      [HELIX]: { get_helix_state: { active: "v3.3.0", downloaded: true }, list_releases: { releases } },
      [MULTI]: multi({ helixsr: { installed: "v3.3.0", available: "v3.4.1", update_available: true } }),
    },
  });
  await syncUpdates();
  assert.deepEqual([tool("helixsr").state, tool("helixsr").latest], ["available", "v3.4.1"]);
  assert.match(tool("helixsr").note, /NVIDIA's licence/);
  assert.deepEqual([state.started, state.installs], [[], []]);
});

test("if two plugins bring the same tool, only the newer one installs it", async () => {
  const { syncUpdates, state, tool } = setup({
    plugins: {
      [MAKO]: { check_mako_installed: mako("2.1", "2.2"), install_mako: { success: true } },
      [MULTI]: multi({}, { mako_check_mako_installed: mako("2.1", "2.3"), mako_install_mako: { success: true } }),
    },
  });
  await syncUpdates();
  assert.deepEqual(plain(state.installs), [["mako_install_mako"]]);
  assert.equal(tool("mako").version, "2.3");
});

test("one plugin that does not answer does not stop the others", async () => {
  const { syncUpdates, tool } = setup({
    plugins: { [MAKO]: {}, [FRAMEGEN]: { run_install_fgmod: { status: "success" } } }, plan: { optiscaler: { version: "1", latest: "2", variant: "" } },
  });
  await syncUpdates();
  assert.equal(tool(MAKO).state, "unknown");
  assert.equal(tool("optiscaler").state, "updated");
});

test("frozen and disabled plugins are left out", async () => {
  const { syncUpdates, state } = setup({ loader: { "utilities/settings/get": [MAKO], "loader/get_plugins": [{ name: LSFG, disabled: true }, { name: HELIX }] } });
  await syncUpdates(true);
  assert.deepEqual([state.skipped, state.force], [[MAKO, LSFG], true]);
});

test("nothing is asked when it is not due", async () => {
  const { syncUpdates, state } = setup({ plugins: { [MAKO]: {} }, plan: { installed: undefined, message: "Close your game first." } });
  assert.equal(await syncUpdates(true), "Close your game first.");
  assert.deepEqual([state.asked, state.report], [[], null]);
});

test("without Decky's connection nothing breaks", async () => {
  const { syncUpdates, tool } = setup({ backend: false, plugins: { [MAKO]: {} } });
  assert.equal(await syncUpdates(), "news");
  assert.equal(tool(MAKO).state, "unknown");
});

test("Apex Neural Rendering is reported like the others", async () => {
  const { syncUpdates, tool } = setup({ anr: { id: "anr", state: "updated" } });
  await syncUpdates();
  assert.equal(tool("anr").state, "updated");
  const broken = setup({ anr: () => Promise.reject(new Error("gone")) });
  await broken.syncUpdates();
  assert.equal(broken.tool("anr").state, "failed");
});

test("two requests at once are one run", async () => {
  const { syncUpdates, state } = setup({ plugins: { [MAKO]: { check_mako_installed: mako("1", "2"), install_mako: { success: true } } } });
  await Promise.all([syncUpdates(), syncUpdates(true)]);
  assert.equal(state.installs.length, 1);
  await syncUpdates();
  assert.equal(state.installs.length, 2);
});

test("plugin updates go to Decky's own window, with their checksums", async () => {
  const { installPlugins, state } = setup({ offers: [{ name: MAKO, current: "1", latest: "2", url: "https://x/a.zip", sha256: "ab" }] });
  await installPlugins();
  assert.deepEqual(state.sent, [{ name: MAKO, artifact: "https://x/a.zip", version: "2", hash: "ab", install_type: 2 }]);
  const none = setup();
  await none.installPlugins();
  assert.equal(none.state.sent, null);
});

test("it looks after a minute and then every ten", () => {
  const { watchUpdates, state } = setup();
  watchUpdates()();
  assert.deepEqual(state.timers, [60_000, 600_000]);
});

test("a plugin that hangs does not hold up the others", async () => {
  const { syncUpdates, tool } = setup({
    hurry: true, // its time is up at once
    plugins: { [MAKO]: { check_mako_installed: () => new Promise(() => undefined) }, [FRAMEGEN]: { run_install_fgmod: { status: "success" } } },
    plan: { optiscaler: { version: "1", latest: "2", variant: "" } },
  });
  await syncUpdates();
  assert.equal(tool(MAKO).state, "unknown");
  assert.match(tool(MAKO).note, /did not answer/);
  assert.equal(tool("optiscaler").state, "updated");
});

test("news is shown, and silence is not", async () => {
  for (const [plan, expected] of [[{}, ["news"]], [{ installed: undefined }, []]]) {
    const { watchUpdates, state } = setup({ plan });
    watchUpdates();
    assert.deepEqual(state.toasts, []);
    state.runs[60_000]();
    await new Promise(setImmediate);
    assert.deepEqual(state.toasts, expected);
  }
});
