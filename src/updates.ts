import { toaster } from "@decky/api";

import { PluginUpdate, ToolUpdate, UpdatePlan, updateAnr, updatePlan, updatePlugins, updateReport, updateStart } from "./api";

const MULTI = "Decky MultiFrameGen";
const MAKO = "MAKO - Frame Generation";
const FRAMEGEN = "Decky-Framegen";
const LSFG = "Decky LSFG-VK";
const HELIX = "HelixSR Manager";
const LICENCE = "Its setup downloads a file under NVIDIA's licence and builds on your graphics card, so only you can start it. Open";
const MINUTE = 60_000;

/** Decky's own connection. Undocumented: it may be missing. */
function decky<T>(route: string, ...args: unknown[]): Promise<T> {
  const backend = (window as unknown as { DeckyBackend?: { call: (route: string, ...args: unknown[]) => Promise<T> } }).DeckyBackend;
  return backend ? backend.call(route, ...args) : Promise.reject(new Error("Decky did not answer"));
}

/** Ask another plugin. Without a limit, a plugin that hangs would stop all later updates. */
function ask<T>(plugin: string, method: string, minutes: number, ...args: unknown[]): Promise<T> {
  let timer: ReturnType<typeof setTimeout>;
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${plugin} did not answer`)), minutes * MINUTE);
  });
  return Promise.race([decky<T>("loader/call_plugin_method", plugin, method, ...args), late]).finally(() => clearTimeout(timer));
}

interface Offer extends ToolUpdate {
  /** Resolves to what went wrong, or "". */
  install?: () => Promise<string>;
}

interface Answer {
  ok?: boolean;
  success?: boolean;
  status?: string;
  error?: string | null;
  message?: string | null;
}

interface Part {
  installed?: string | null;
  available?: string | null;
  update_available?: boolean;
}

interface Mako {
  installed?: boolean;
  installed_engine_version?: string | null;
  expected_engine_version?: string | null;
  engine_version_known?: boolean;
  engine_update_required?: boolean;
}

const problem = (answer: Answer): string =>
  answer.ok || answer.success || answer.status === "success" || answer.status === "started" ? "" : answer.error || answer.message || "It did not work";

/** Above 0 if `a` is the newer version. */
export function compare(a: string, b: string): number {
  const [left, right] = [a, b].map((text) => (text.match(/\d+/g) ?? []).map(Number));
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    const difference = (left[i] ?? 0) - (right[i] ?? 0);
    if (difference) return difference;
  }
  return 0;
}

function offer(id: string, name: string, version: string, latest: string, wanted: boolean, install: Offer["install"], note = ""): Offer {
  return { id, name, version, latest, state: wanted ? "available" : "current", note: wanted ? note : "", install: wanted ? install : undefined };
}

/** For a tool that comes inside its plugin: an older plugin must not take a newer tool back. */
const bundled = (wanted: unknown, version: string, latest: string) => !!wanted && compare(latest, version) >= 0;

function mako(plugin: string, prefix: string, status: Mako): Offer[] {
  if (!status.installed) return [];
  const version = status.installed_engine_version ?? "";
  const latest = status.expected_engine_version ?? "";
  const wanted = bundled(status.engine_update_required, version, latest);
  if (status.engine_version_known === false) {
    return [offer("mako", "MAKO", version, latest, wanted, undefined, `It was not installed by this plugin. Open ${plugin} to change that.`)];
  }
  return [offer("mako", "MAKO", version, latest, wanted, async () => problem(await ask<Answer>(plugin, `${prefix}install_mako`, 15)))];
}

/** These answer at once and install in the background. */
function job(start: string, status: string) {
  return async (): Promise<string> => {
    const failed = problem(await ask<Answer>(MULTI, start, 1));
    if (failed) return failed;
    for (const end = Date.now() + 20 * MINUTE; Date.now() < end; ) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
      const now = (await ask<{ job?: { state?: string; error?: string; message?: string } }>(MULTI, status, 1)).job;
      if (now?.state !== "running") return now?.state === "failed" ? now.error || now.message || "It did not work" : "";
    }
    return "It takes too long";
  };
}

async function multi(): Promise<Offer[]> {
  const found = await ask<Record<string, Part | undefined>>(MULTI, "check_updates", 2);
  const offers: Offer[] = [];
  const add = (key: string, id: string, name: string, install?: Offer["install"], note = "") => {
    const part = found[key];
    if (!part?.installed) return;
    const [version, latest] = [part.installed, part.available ?? ""];
    const wanted = key === "optiscaler" ? bundled(part.update_available, version, latest) : !!part.update_available;
    offers.push(offer(id, name, version, latest, wanted, install, note));
  };
  add("optiscaler", "optiscaler", "OptiScaler", job("optiscaler_install", "optiscaler_status"));
  add("fsr4injector", "fsr4", "FSR4 Injector", job("fsr4_install", "fsr4_status"));
  add("anrfg", "anrfg", "ANR FG", job("anr_install", "anr_status"));
  add("helixsr", "helixsr", "HelixSR", undefined, `${LICENCE} ${MULTI}.`);
  return offers.concat(mako(MULTI, "mako_", await ask<Mako>(MULTI, "mako_check_mako_installed", 1)));
}

async function helix(): Promise<Offer[]> {
  const state = await ask<{ active?: string | null; downloaded?: boolean }>(HELIX, "get_helix_state", 1);
  if (!state.active || !state.downloaded) return [];
  const { releases } = await ask<{ releases?: { tag: string; prerelease?: boolean }[] }>(HELIX, "list_releases", 2);
  const latest = (releases ?? [])
    .filter((release) => !release.prerelease && !/\d[._-]?(alpha|beta|rc|pre|dev|test)/i.test(release.tag))
    .reduce((best, release) => (compare(release.tag, best) > 0 ? release.tag : best), "");
  return [offer("helixsr", "HelixSR", state.active, latest, compare(latest, state.active) > 0, undefined, `${LICENCE} ${HELIX}.`)];
}

/** What every installed plugin offers. If two bring the same tool, the newer one counts, or they would undo each other's update. */
async function collect({ installed, optiscaler, lsfg }: UpdatePlan): Promise<Offer[]> {
  const sources: Record<string, () => Promise<Offer[]>> = {
    [MAKO]: async () => mako(MAKO, "", await ask<Mako>(MAKO, "check_mako_installed", 1)),
    [FRAMEGEN]: async () => {
      if (!optiscaler) return [];
      const { version, latest, variant } = optiscaler;
      const install = async () => problem(await ask<Answer>(FRAMEGEN, "run_install_fgmod", 15, ...(variant ? [variant] : [])));
      return [offer("optiscaler", "OptiScaler", version, latest, compare(latest, version) > 0, install)];
    },
    [LSFG]: async () => {
      const install = async () => problem(await ask<Answer>(LSFG, "install_lsfg_vk", 15));
      const there = lsfg || (await ask<{ installed?: boolean }>(LSFG, "check_lsfg_vk_installed", 1)).installed;
      return there ? [offer("lsfg", "Decky LSFG-VK", installed[LSFG], installed[LSFG], lsfg, install)] : [];
    },
    [HELIX]: helix,
    [MULTI]: multi,
  };
  const best = new Map<string, Offer>();
  for (const [plugin, look] of Object.entries(sources)) {
    if (!(plugin in installed)) continue;
    let offers: Offer[];
    try {
      offers = await look();
    } catch (error) {
      offers = [{ id: plugin, name: plugin, version: "", latest: "", state: "unknown", note: String(error) }];
    }
    for (const item of offers) {
      const other = best.get(item.id);
      if (!other || compare(item.latest, other.latest) > 0) best.set(item.id, item);
    }
  }
  return [...best.values()];
}

async function run(force: boolean): Promise<string> {
  const frozen = await decky<string[]>("utilities/settings/get", "frozenPlugins", []).catch(() => []);
  const all = await decky<{ name: string; disabled?: boolean }[]>("loader/get_plugins").catch(() => []);
  const plan = await updatePlan([...frozen, ...all.filter((plugin) => plugin.disabled).map((plugin) => plugin.name)], force);
  if (!plan.installed) return plan.message ?? "";
  const tools: ToolUpdate[] = [];
  for (const { install, ...tool } of await collect(plan as UpdatePlan)) {
    tools.push(tool);
    if (!install) continue;
    const answer = await updateStart(tool.id, tool.latest);
    if (answer !== "yes") {
      tool.state = answer === "later" ? "waiting" : "failed";
      tool.note = answer === "later" ? "Goes on when you have closed the game." : "Tried 3 times. Open its plugin to see why.";
      continue;
    }
    const failed = await install().catch(String);
    tool.state = failed ? "failed" : "updated";
    tool.note = failed;
    if (!failed) tool.version = tool.latest;
  }
  const anr = await updateAnr().catch(
    (error): ToolUpdate => ({ id: "anr", name: "Apex Neural Rendering", version: "", latest: "", state: "failed", note: String(error) }),
  );
  if (anr) tools.push(anr);
  return updateReport(tools);
}

let current: Promise<string> | undefined;

/** One run at a time. Without `force` nothing happens until it is due. */
export function syncUpdates(force = false): Promise<string> {
  current ??= run(force).finally(() => (current = undefined));
  return current;
}

/** Decky shows its own window with all of them and asks. AutoOpt is the last one, because Decky restarts it then. */
export async function installPlugins(): Promise<void> {
  const requests = (await updatePlugins()).map(({ name, latest, url, sha256 }: PluginUpdate) => ({
    name,
    artifact: url,
    version: latest,
    hash: sha256,
    install_type: 2, // an update
  }));
  if (requests.length) await decky("utilities/install_plugins", requests);
}

/** Looks a minute after the start, not while Steam itself is starting, and then every ten minutes whether it is time again. */
export function watchUpdates(): () => void {
  const look = () =>
    syncUpdates()
      .then((news) => news && toaster.toast({ title: "AutoOpt AI", body: news }))
      .catch((error) => console.error("[AutoOpt AI]", error));
  const first = setTimeout(look, MINUTE);
  const timer = setInterval(look, 10 * MINUTE);
  return () => {
    clearTimeout(first);
    clearInterval(timer);
  };
}
