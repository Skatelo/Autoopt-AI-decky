import { callable } from "@decky/api";

export type Provider = "gemini" | "openai" | "claude" | "deepseek" | "openrouter";
export type SearchProvider = "auto" | "tinyfish" | "tavily" | "brave" | "duckduckgo";

export type Status =
  | "new"
  | "queued"
  | "working"
  | "waiting"
  | "optimized"
  | "restored"
  | "no_config"
  | "advice"
  | "needs_key"
  | "skipped"
  | "error"
  | "postponed"
  | "uninstalled";

export interface StackItem {
  id: string;
  name: string;
  active: boolean;
  /** The upscaler or frame generator that OptiScaler runs. */
  uses?: string;
}

export interface Change {
  file: string;
  section: string;
  key: string;
  old: string | null;
  new: string;
  reason: string;
}

export interface FpsSide {
  average: number;
  low: number;
  minutes: number;
}

export interface FpsReport {
  before: FpsSide | null;
  after: FpsSide | null;
  verdict: "" | "better" | "same" | "mixed" | "worse";
  text: string;
}

export interface GameRecord {
  appid: string;
  name: string;
  status: Status;
  message?: string;
  summary?: string;
  stack?: StackItem[];
  /** Tips against ghosting and artifacts. */
  picture?: string[];
  /** What the player says looks wrong. 0: nothing. */
  artifact?: number;
  /** Console Smoothness: chosen by the player. */
  pace?: boolean;
  /** What is switched off in Apex Neural Rendering, so that MAKO makes the frames. */
  paired?: { file: string }[];
  /** False: the player wants ANR to make its own frames. */
  pair?: boolean;
  /** What Console Smoothness follows. 0: the game and Steam's Frame Limit, 1: only the game, 2: only Steam. */
  pace_by?: number;
  /** Frames shown per real frame, chosen by the player. 0: AutoOpt finds out. */
  framegen?: number;
  sources?: string[];
  changes?: Change[];
  /** Settings to choose in the game's own menu, for games that cannot be edited. */
  advice?: Pick<Change, "key" | "new" | "reason">[];
  /** Graphics driver options the AI chose for this game. */
  driver?: { env: string; name: string; reason: string }[];
  /** What became of them in Steam: `asked` by the AI, `added` to the launch options. */
  driver_set?: { asked?: string[]; added?: string[] };
  /** The newer upscaler that fits this game, or "". */
  upgradable?: "" | "fsr4" | "dlss";
  /** 0: AutoOpt decides, 1: on, 2: off, 3: on and it shows its version. */
  upgrade_choice?: number;
  upgrade?: { mode?: string; text?: string };
  /** What a new graphics driver did to this game. */
  driver_test?: string;
  /** Result of the graphics clock test. */
  clock?: { mode: "high" | "auto"; text: string } | null;
  /** The last time the AI used the game's own menu. */
  menu?: { running?: boolean; message?: string; changes?: Pick<Change, "key" | "old" | "new">[]; left?: string[] };
  fps?: FpsReport | null;
  /** No site with settings or tests of this game was found. */
  predicted?: boolean;
  /** Result of the last play test. */
  test?: string;
  time?: number;
  has_backup?: boolean;
  updated?: boolean;
}

export interface PluginState {
  settings: {
    auto_optimize: boolean;
    web_search: boolean;
    driver: boolean;
    updates: boolean;
    provider: Provider;
    search_provider: SearchProvider;
    models: Partial<Record<Provider, string>>;
    base_url: string;
    key_hints: Partial<Record<Provider, string>>;
    search_key_hints: Partial<Record<SearchProvider, string>>;
    ready: boolean;
  };
  default_models: Record<Provider, string>;
  hardware: { model?: string; name?: string; gpu?: string; refresh_hz?: number };
  /** The graphics drivers in use, and their last change. `time` is in seconds. */
  drivers: { system?: string; versions?: Record<string, string>; change?: string; time?: number };
  /** Driver options that do something with the current driver. */
  driver_env: string[];
  cores: { findings: CoreFinding[] };
  games: GameRecord[];
  last: string;
  busy: string;
  measuring: string[];
  fps_problem: string;
  /** `checked` is in seconds. */
  updates: { checked: number; tools: ToolUpdate[]; plugins: PluginUpdate[]; problem: string };
  settings_dir: string;
}

/** An upscaler or frame generator. */
export interface ToolUpdate {
  id: string;
  name: string;
  version: string;
  latest: string;
  state: "current" | "available" | "updated" | "updating" | "waiting" | "failed" | "unknown";
  note: string;
}

/** A new version of a Decky plugin. */
export interface PluginUpdate {
  name: string;
  current: string;
  latest: string;
  url: string;
  sha256: string;
}

export interface UpdatePlan {
  /** Plugins and their versions. */
  installed: Record<string, string>;
  optiscaler: { version: string; latest: string; variant: string } | null;
  lsfg: boolean;
}

export interface KeyForm {
  provider: Provider;
  model: string;
  api_key: string;
  base_url: string;
  search_provider: SearchProvider;
  search_key: string;
}

export interface CoreFinding {
  state: "on" | "possible" | "none" | "blocked";
  label: string;
  detail: string;
  url: string;
}

export interface Result {
  ok: boolean;
  message: string;
}

export const UPDATE_EVENT = "autoopt_update";

export type PhoneState = "opening" | "waiting" | "testing" | "failed" | "done" | "closed";
export const PHONE_EVENT = "autoopt_phone";

/** The running game right now. Empty if none is running. */
export interface Live {
  name?: string;
  fps?: string;
  pace?: string;
  text?: string;
}

export const getState = callable<[], PluginState>("get_state");
export const setToggle = callable<[name: "auto_optimize" | "web_search" | "driver" | "updates", value: boolean], PluginState>("set_toggle");
export const saveKeys = callable<[form: KeyForm], Result>("save_keys");
export const forgetKey = callable<[kind: "ai" | "search", provider: string], Result>("forget_key");
export const testConnection = callable<[], Result>("test_connection");
export const phoneStart = callable<[], Result & { url: string }>("phone_start");
export const phoneStop = callable<[url: string], void>("phone_stop");
export const gameClosed = callable<[appid: string], void>("game_closed");
export const gameStarting = callable<[appid: string], void>("game_starting");
export const launchFinished = callable<[appid: string], void>("launch_finished");
export const reoptimize = callable<[appid: string], Result>("reoptimize");
export const optimizeGames = callable<[appids: string[]], Result>("optimize_games");
export const driverNews = callable<[], string>("driver_news");
export const driverJobs = callable<[], string[]>("driver_jobs");
export const driverOptions = callable<[appid: string, current: string], string>("driver_options");
export const driverWritten = callable<[appid: string, current: string], void>("driver_written");
export const updatePlan = callable<[skip: Array<string>, force: boolean], Partial<UpdatePlan> & { message?: string }>("update_plan");
export const updateStart = callable<[tool: string, version: string], "yes" | "no" | "later">("update_start");
export const updateAnr = callable<[], ToolUpdate | null>("update_anr");
export const updateReport = callable<[tools: ToolUpdate[]], string>("update_report");
export const updatePlugins = callable<[], PluginUpdate[]>("update_plugins");
export const menuStart = callable<[appid: string], Result>("menu_start");
export const menuStop = callable<[], void>("menu_stop");
export const setFramegen = callable<[appid: string, multiplier: number], Result>("set_framegen");
export const setArtifact = callable<[appid: string, kind: number], Result>("set_artifact");
export const setPace = callable<[appid: string, on: boolean], Result>("set_pace");
export const setPair = callable<[appid: string, on: boolean], Result>("set_pair");
export const setPaceBy = callable<[appid: string, by: number], Result>("set_pace_by");
export const steamLimit = callable<[fps: number, limits: boolean], void>("steam_limit");
export const getLive = callable<[], Live>("live");
export const checkCounter = callable<[], Result & { hidden?: boolean }>("counter");
export const setUpgrade = callable<[appid: string, choice: number], Result>("set_upgrade");
export const restore = callable<[appid: string], Result>("restore");
