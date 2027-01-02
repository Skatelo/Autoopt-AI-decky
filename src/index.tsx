import { addEventListener, definePlugin, removeEventListener, toaster } from "@decky/api";
import {
  ButtonItem,
  DropdownItem,
  Field,
  Navigation,
  PanelSection,
  PanelSectionRow,
  Router,
  Spinner,
  ToggleField,
  showModal,
  staticClasses,
  useQuickAccessVisible,
} from "@decky/ui";
import { useCallback, useEffect, useState } from "react";
import { FaMagic } from "react-icons/fa";

import {
  Change,
  FpsReport,
  FpsSide,
  GameRecord,
  KeyForm,
  Live,
  PHONE_EVENT,
  PluginState,
  Provider,
  Result,
  SearchProvider,
  Status,
  UPDATE_EVENT,
  checkCounter,
  driverNews,
  forgetKey,
  getLive,
  getState,
  menuStart,
  menuStop,
  reoptimize,
  restore,
  saveKeys,
  setFramegen,
  setArtifact,
  setPace,
  setPaceBy,
  setPair,
  setUpgrade,
  setToggle,
  testConnection,
} from "./api";
import { PasteField } from "./PasteField";
import { PhoneModal } from "./PhoneModal";
import { PickGames } from "./PickGames";
import { syncDrivers } from "./drivers";
import { watchGames } from "./lifecycle";
import { watchLimit } from "./limit";
import { overlayShown, renewOverlay, showOverlay } from "./overlay";
import { installPlugins, syncUpdates, watchUpdates } from "./updates";

const PROVIDERS: { data: Provider; label: string }[] = [
  { data: "gemini", label: "Gemini" },
  { data: "openai", label: "OpenAI" },
  { data: "claude", label: "Claude" },
  { data: "deepseek", label: "DeepSeek" },
  { data: "openrouter", label: "OpenRouter / Custom" },
];

const SEARCH_PROVIDERS: { data: SearchProvider; label: string }[] = [
  { data: "auto", label: "Auto / Native" },
  { data: "tinyfish", label: "TinyFish (free key)" },
  { data: "tavily", label: "Tavily" },
  { data: "brave", label: "Brave Search" },
  { data: "duckduckgo", label: "DuckDuckGo Free" },
];

const PACE_BY = [
  { data: 0, label: "Game + Steam's Frame Limit", text: "Steam's Frame Limit stays on. When the game runs slower than that, the screen follows the game." },
  { data: 1, label: "Only the game's FPS", text: "The screen follows the game. Steam's Frame Limit is off while you play and comes back afterwards." },
  { data: 2, label: "Only Steam's Frame Limit", text: "The screen stays at the limit you set in Steam's Performance tab, even if the game runs slower." },
];

const STATUS: Record<Status, { text: string; color: string }> = {
  new: { text: "Not optimized yet", color: "#8b929a" },
  queued: { text: "Queued", color: "#66c0f4" },
  working: { text: "Optimizing…", color: "#66c0f4" },
  waiting: { text: "Waiting for the game to close", color: "#66c0f4" },
  optimized: { text: "Optimized", color: "#59bf40" },
  restored: { text: "Original files restored", color: "#8b929a" },
  advice: { text: "Recommended settings ready", color: "#66c0f4" },
  no_config: { text: "No editable graphics settings", color: "#e5b143" },
  needs_key: { text: "API key needed", color: "#e5b143" },
  skipped: { text: "Not optimized", color: "#8b929a" },
  error: { text: "Not optimized", color: "#e35e5e" },
  postponed: { text: "Waiting for the AI provider", color: "#e5b143" },
  uninstalled: { text: "Not installed", color: "#8b929a" },
};

const UPGRADE = [
  { data: 0, label: "Automatic" },
  { data: 1, label: "On" },
  { data: 3, label: "On, show its version in the game" },
  { data: 2, label: "Off" },
];

// The numbers are those of clarity.py.
const ARTIFACT = [
  { data: 0, label: "Nothing" },
  { data: 1, label: "Shimmer or flicker" },
  { data: 2, label: "Bright outlines" },
  { data: 3, label: "Edges warp or tear when things move" },
  { data: 4, label: "Text and markers smear" },
  { data: 5, label: "Coloured dots or blocks" },
];

const FRAMEGEN = [
  { data: 0, label: "Detect automatically" },
  { data: 1, label: "Off" },
  ...[2, 3, 4, 5, 6].map((times) => ({ data: times, label: `On, ${times}x` })),
];

const isActive = (status?: Status) => status === "queued" || status === "working" || status === "waiting";

function runningAppId(): string {
  try {
    return String(Router.MainRunningApp?.appid ?? "");
  } catch {
    return "";
  }
}

function Badge({ text, active }: { text: string; active: boolean }) {
  return (
    <span
      style={{
        display: "inline-block",
        margin: "2px 4px 2px 0",
        padding: "2px 8px",
        borderRadius: 4,
        fontSize: 11,
        background: active ? "#1a9fff" : "#3d4450",
        color: "#fff",
      }}
    >
      {text}
      {active ? "" : " (installed)"}
    </span>
  );
}

const VERDICT: Record<FpsReport["verdict"], string> = {
  "": "#8b929a",
  better: "#59bf40",
  same: "#66c0f4",
  mixed: "#e5b143",
  worse: "#e35e5e",
};

function Fps({ fps, measuring, problem }: { fps?: FpsReport | null; measuring: boolean; problem: string }) {
  const row = (name: string, side?: FpsSide | null) =>
    side && (
      <div>
        {name}: <b>{side.average} FPS</b> · 1% low {side.low} · measured {side.minutes} min
      </div>
    );
  if (!fps && !measuring && !problem) return null;
  return (
    <div style={{ marginTop: 4, fontSize: 12 }}>
      {row("Before", fps?.before)}
      {row("After", fps?.after)}
      {fps?.text && <div style={{ color: VERDICT[fps.verdict] }}>{fps.text}</div>}
      {measuring ? (
        <div style={{ opacity: 0.8 }}>Measuring FPS while you play. The result updates when you close the game.</div>
      ) : (
        !fps && problem && <div style={{ opacity: 0.8 }}>{problem}</div>
      )}
    </div>
  );
}

function GameCard({ game, usable, measuring, problem }: { game: GameRecord; usable: string[]; measuring: boolean; problem: string }) {
  const status = STATUS[game.status];
  const changes = game.changes ?? [];
  const small = { fontSize: 12, opacity: 0.8 };
  return (
    <Field focusable highlightOnFocus childrenLayout="below" bottomSeparator="none" label={game.name}>
      <div style={{ width: "100%", textAlign: "left", overflowWrap: "anywhere", lineHeight: 1.45 }}>
        <div style={small}>AppID {game.appid}</div>
        <div style={{ color: status.color, fontWeight: 600 }}>
          {status.text}
          {game.status === "optimized" && ` · ${changes.length} ${changes.length === 1 ? "change" : "changes"}`}
        </div>
        {game.message && <div style={small}>{game.message}</div>}
        {game.predicted && (game.status === "optimized" || game.status === "advice") && (
          <div style={{ color: "#e5b143", fontSize: 12 }}>
            Predicted: no tested settings for this game were found yet. Play it for a few minutes, and AutoOpt checks how well they fit.
          </div>
        )}
        {game.test && <div style={{ color: "#66c0f4", fontSize: 12 }}>{game.test}</div>}
        {(game.driver ?? []).map((item) => (
          <div key={item.env} style={small}>
            Graphics driver: <b>{item.name}</b>{" "}
            {!usable.includes(item.env)
              ? "(off: not for the current driver, or driver tuning is off)"
              : !game.driver_set?.asked?.includes(item.env)
              ? "(not in the launch options yet)"
              : game.driver_set.added?.includes(item.env)
                ? "(on from the next start)"
                : "(your own launch options were kept)"}
            . {item.reason}
          </div>
        ))}
        {game.clock && <div style={small}>{game.clock.text}</div>}
        {game.upgrade?.text && <div style={{ color: "#66c0f4", fontSize: 12 }}>{game.upgrade.text}</div>}
        {game.driver_test && <div style={{ color: "#66c0f4", fontSize: 12 }}>{game.driver_test}</div>}
        <Fps fps={game.fps} measuring={measuring} problem={problem} />
        {game.updated && <div style={small}>The game was updated since. Re-optimize if it reset its settings.</div>}
        {!!game.stack?.length && (
          <div style={{ marginTop: 4 }}>
            {game.stack.map((item) => (
              <Badge key={item.id} text={item.uses ? `${item.name}: ${item.uses}` : item.name} active={item.active} />
            ))}
          </div>
        )}
        {!!game.paired?.length && (
          <div style={{ color: "#66c0f4", fontSize: 12 }}>Apex Neural Rendering keeps the picture, and MAKO makes the frames.</div>
        )}
        {game.picture?.map((tip) => (
          <div key={tip} style={{ color: "#e5b143", fontSize: 12, marginTop: 4 }}>
            Cleaner picture: {tip}
          </div>
        ))}
        {game.summary && <div style={{ ...small, marginTop: 4 }}>{game.summary}</div>}
        {!!game.sources?.length && <div style={{ ...small, marginTop: 4 }}>Sources: {game.sources.join(", ")}</div>}
      </div>
    </Field>
  );
}

function ChangeList({ game }: { game: GameRecord }) {
  const [open, setOpen] = useState(false);
  const advice = game.status === "advice";
  const changes: (Partial<Change> & Pick<Change, "key" | "new" | "reason">)[] = (advice ? game.advice : game.changes) ?? [];
  if (!changes.length) return null;
  return (
    <>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={() => setOpen(!open)}>
          {`${open ? "Hide" : "Show"} ${advice ? "Settings" : "Changes"}`}
        </ButtonItem>
      </PanelSectionRow>
      {open &&
        changes.map((change) => (
          <PanelSectionRow key={`${change.file}|${change.section}|${change.key}`}>
            <Field focusable highlightOnFocus childrenLayout="below" label={change.key} description={change.reason}>
              <div style={{ width: "100%", textAlign: "left", fontSize: 12, overflowWrap: "anywhere" }}>
                {advice ? <b>{change.new}</b> : `${change.old ?? "not set"} → ${change.new}`}
              </div>
            </Field>
          </PanelSectionRow>
        ))}
    </>
  );
}

function MenuControl({ game, act }: { game: GameRecord; act: (action: Promise<Result>) => Promise<void> }) {
  const menu = game.menu ?? {};
  if (!menu.running && !(game.status === "advice" && game.advice?.length)) return null;
  const start = async () => {
    const result = await menuStart(game.appid);
    if (result.ok) Navigation.CloseSideMenus(); // the AI needs the game in front
    return result;
  };
  return (
    <>
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          description={
            menu.running ? undefined : "Start the game and wait for its main menu first. Pictures of the game are sent to your AI provider while it works."
          }
          onClick={() => (menu.running ? menuStop() : act(start()))}
        >
          {menu.running ? "Stop the AI" : "Let AI Set These in the Game"}
        </ButtonItem>
      </PanelSectionRow>
      {menu.message && (
        <PanelSectionRow>
          <Field focusable highlightOnFocus childrenLayout="below" label={menu.running ? "AI is using the menu" : "AI in the game's menu"}>
            <div style={{ width: "100%", textAlign: "left", fontSize: 12, overflowWrap: "anywhere", lineHeight: 1.45 }}>
              <div>{menu.message}</div>
              {menu.changes?.map((change) => (
                <div key={change.key}>
                  {change.key}: {change.old} → <b>{change.new}</b>
                </div>
              ))}
              {!!menu.left?.length && <div style={{ opacity: 0.8 }}>Not set: {menu.left.join(", ")}</div>}
            </div>
          </Field>
        </PanelSectionRow>
      )}
    </>
  );
}

function formFor(state: PluginState, provider: Provider): KeyForm {
  return {
    provider,
    model: state.settings.models[provider] ?? "",
    api_key: "",
    base_url: state.settings.base_url,
    search_provider: state.settings.search_provider,
    search_key: "",
  };
}

function KeySettings({ state, refresh }: { state: PluginState; refresh: () => Promise<void> }) {
  const { settings } = state;
  const [form, setForm] = useState(() => formFor(state, settings.provider));
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>();
  const edit = (values: Partial<KeyForm>) => setForm((current) => ({ ...current, ...values }));
  // Keys saved from the phone can change the provider.
  useEffect(() => setForm(formFor(state, settings.provider)), [settings.provider, settings.search_provider, settings.base_url]);

  const run = async (action: () => Promise<Result>) => {
    setBusy(true);
    setResult(undefined);
    try {
      setResult(await action());
      await refresh();
    } catch (error) {
      setResult({ ok: false, message: String(error) });
    } finally {
      setBusy(false);
    }
  };
  const saveAndTest = async () => {
    const saved = await saveKeys(form);
    if (!saved.ok) return saved;
    edit({ api_key: "", search_key: "" });
    return testConnection();
  };

  const entered = form.api_key.trim();
  const keyHint = settings.key_hints[form.provider];
  const searchHint = settings.search_key_hints[form.search_provider];
  const searchNeedsKey = form.search_provider !== "auto" && form.search_provider !== "duckduckgo";
  return (
    <PanelSection title="API Keys & Provider">
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={busy} onClick={() => showModal(<PhoneModal />)}>
          Enter Keys on Phone (QR Code)
        </ButtonItem>
      </PanelSectionRow>
      <PanelSectionRow>
        <DropdownItem
          label="AI Provider"
          layout="below"
          rgOptions={PROVIDERS}
          selectedOption={form.provider}
          onChange={(option) =>
            setForm((current) => ({
              ...formFor(state, option.data),
              search_provider: current.search_provider,
              search_key: current.search_key,
            }))
          }
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <PasteField
          label="AI API Key"
          bIsPassword
          catchPaste
          value={form.api_key}
          description={
            entered
              ? `${entered.length} characters entered, ending in ${entered.slice(-4)}. Now press Save & Test Key.`
              : keyHint
                ? `Saved: ${keyHint}. Leave empty to keep it.`
                : "No key saved. Type it, or use Paste on the on-screen keyboard."
          }
          onText={(api_key) => edit({ api_key })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <PasteField
          label="Model Name"
          value={form.model}
          description={`Empty = always the newest (now ${state.default_models[form.provider]})`}
          onText={(model) => edit({ model })}
        />
      </PanelSectionRow>
      {form.provider === "openrouter" && (
        <PanelSectionRow>
          <PasteField
            label="Endpoint"
            value={form.base_url}
            description="OpenRouter, or any OpenAI-compatible URL ending in /v1"
            onText={(base_url) => edit({ base_url })}
          />
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <DropdownItem
          label="Search Provider"
          layout="below"
          rgOptions={SEARCH_PROVIDERS}
          selectedOption={form.search_provider}
          onChange={(option) => edit({ search_provider: option.data, search_key: "" })}
        />
      </PanelSectionRow>
      {searchNeedsKey && (
        <PanelSectionRow>
          <PasteField
            label="Search API Key"
            bIsPassword
            value={form.search_key}
            description={
              searchHint
                ? `Saved: ${searchHint}. Leave empty to keep it.`
                : form.search_provider === "tinyfish"
                  ? "Free key: agent.tinyfish.ai/api-keys. Without a key, DuckDuckGo is used."
                  : "No key: DuckDuckGo is used"
            }
            onText={(search_key) => edit({ search_key })}
          />
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={busy} onClick={() => run(saveAndTest)}>
          {busy ? "Testing…" : "Save & Test Key"}
        </ButtonItem>
      </PanelSectionRow>
      {result && (
        <PanelSectionRow>
          <Field focusable bottomSeparator="none">
            <div style={{ color: result.ok ? "#59bf40" : "#e35e5e", overflowWrap: "anywhere" }}>{result.message}</div>
          </Field>
        </PanelSectionRow>
      )}
      {keyHint && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy} onClick={() => run(() => forgetKey("ai", form.provider))}>
            Remove AI Key
          </ButtonItem>
        </PanelSectionRow>
      )}
      {searchNeedsKey && searchHint && (
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={busy}
            onClick={() => run(() => forgetKey("search", form.search_provider))}
          >
            Remove Search Key
          </ButtonItem>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <Field
          focusable
          bottomSeparator="none"
          description={`Typing is slow? Put a keys.env file in ${state.settings_dir} and restart the plugin.`}
        />
      </PanelSectionRow>
    </PanelSection>
  );
}

/** The running game's real FPS, and whether the screen follows them with Console Smoothness. Needs no FPS counter. */
function LiveCheck() {
  const visible = useQuickAccessVisible();
  const [live, setLive] = useState<Live>({});
  useEffect(() => {
    if (!visible) return;
    let open = true;
    (async () => {
      while (open) {
        try {
          const now = await getLive();
          if (open) setLive(now);
        } catch (error) {
          console.error("[AutoOpt AI]", error);
        }
        await new Promise((resolve) => setTimeout(resolve, 1000));
      }
    })();
    return () => {
      open = false;
    };
  }, [visible]);
  return (
    <PanelSection title="Live Check">
      <PanelSectionRow>
        {live.name ? (
          <Field focusable label={`${live.name}: ${live.fps}`} description={`Console Smoothness: ${live.pace}. ${live.text}`.trim()} />
        ) : (
          <Field focusable label="No game running" description="Start a game and open this menu over it. You then see its FPS here, and whether Console Smoothness works." />
        )}
      </PanelSectionRow>
    </PanelSection>
  );
}

/** Steam's own FPS counter. Steam keeps the setting, so it is read from there and not stored by the plugin. */
function FpsOverlay() {
  const [shown, setShown] = useState(overlayShown);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [problem, setProblem] = useState("");
  /** Steam's "on" is only a setting. While a game runs (some versions draw it only then), see whether the counter is really drawn, and repair it once if not. */
  const check = async () => {
    try {
      let result = await checkCounter();
      if (result.hidden) {
        await renewOverlay();
        result = await checkCounter();
      }
      setProblem(result.ok ? "" : result.message);
    } catch (error) {
      console.error("[AutoOpt AI]", error);
    }
  };
  useEffect(() => {
    if (overlayShown() && runningAppId()) check();
  }, []);
  useEffect(() => {
    const timer = setInterval(() => setShown(overlayShown()), 1000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => setFailed(false), [shown]);
  const change = async (on: boolean) => {
    setBusy(true);
    const done = await showOverlay(on);
    setFailed(!done);
    setShown(overlayShown());
    setProblem("");
    if (on && done && runningAppId()) await check();
    setBusy(false);
  };
  return (
    <ToggleField
      label="Show FPS on Screen"
      description={
        failed || shown === undefined
          ? "Steam did not allow this here. In Game Mode, use the Performance tab of this menu: Performance Overlay Level 1."
          : (shown && problem) || "SteamOS's own FPS counter, shown while you play in Game Mode"
      }
      checked={!!shown}
      disabled={busy || shown === undefined}
      onChange={change}
    />
  );
}

/** The driver comes with the system, so this is only to look at. */
function DriverInfo({ drivers }: { drivers: PluginState["drivers"] }) {
  const versions = Object.entries(drivers.versions ?? {});
  if (!versions.length) return null;
  return (
    <PanelSection title="Graphics Driver">
      <PanelSectionRow>
        <Field focusable highlightOnFocus childrenLayout="below" label={drivers.system || "This system"}>
          <div style={{ width: "100%", textAlign: "left", fontSize: 12, overflowWrap: "anywhere", lineHeight: 1.45 }}>
            {versions.map(([name, version]) => (
              <div key={name}>
                {name}: <b>{version}</b>
              </div>
            ))}
            <div style={{ opacity: 0.8, marginTop: 4 }}>
              {drivers.change
                ? `Changed on ${new Date((drivers.time ?? 0) * 1000).toLocaleDateString()}: ${drivers.change}`
                : "Updated together with the system. If it changes, AutoOpt measures your games again."}
            </div>
          </div>
        </Field>
      </PanelSectionRow>
    </PanelSection>
  );
}

const UPDATE: Record<string, { text: string; color: string }> = {
  current: { text: "up to date", color: "#59bf40" },
  available: { text: "new version", color: "#e5b143" },
  updating: { text: "updating", color: "#66c0f4" },
  waiting: { text: "waiting", color: "#66c0f4" },
  failed: { text: "not updated", color: "#e35e5e" },
  unknown: { text: "not checked", color: "#8b929a" },
};

function ToolUpdates({ state, toggle, refresh }: { state: PluginState; toggle: (value: boolean) => void; refresh: () => Promise<void> }) {
  const { checked, tools, plugins, problem } = state.updates;
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const run = async (action: () => Promise<string | void>) => {
    setBusy(true);
    setNews("");
    try {
      setNews((await action()) || "");
    } catch (error) {
      setNews(String(error));
    }
    await refresh();
    setBusy(false);
  };
  return (
    <PanelSection title="Tool Updates">
      <PanelSectionRow>
        <ToggleField
          label="Keep Tools Up to Date"
          description="Updates your upscalers and frame generators once a day while no game is running. Your settings stay."
          checked={state.settings.updates}
          onChange={toggle}
        />
      </PanelSectionRow>
      {(!!tools.length || problem || news) && (
        <PanelSectionRow>
          <Field focusable highlightOnFocus childrenLayout="below" label={checked ? `Checked ${new Date(checked * 1000).toLocaleString()}` : "Not checked yet"}>
            <div style={{ width: "100%", textAlign: "left", fontSize: 12, overflowWrap: "anywhere", lineHeight: 1.45 }}>
              {tools.map((tool) => (
                <div key={tool.id}>
                  {[tool.name, tool.version].filter(Boolean).join(" ")}: <span style={{ color: UPDATE[tool.state]?.color }}>{UPDATE[tool.state]?.text}</span>
                  {tool.state === "available" && ` ${tool.latest}`}
                  {tool.note && <div style={{ opacity: 0.8 }}>{tool.note}</div>}
                </div>
              ))}
              {problem && <div style={{ color: "#e5b143" }}>{problem}</div>}
              {news && <div style={{ marginTop: 4 }}>{news}</div>}
            </div>
          </Field>
        </PanelSectionRow>
      )}
      {!!plugins.length && (
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={busy}
            description={plugins.map((item) => `${item.name} ${item.current} → ${item.latest}`).join(", ")}
            onClick={() => run(installPlugins)}
          >
            {`Install ${plugins.length} Plugin ${plugins.length === 1 ? "Update" : "Updates"}`}
          </ButtonItem>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={busy} onClick={() => run(async () => (await syncUpdates(true)) || "Nothing new.")}>
          {busy ? "Working…" : "Check and Update Now"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

function Content() {
  const [state, setState] = useState<PluginState>();
  const [failed, setFailed] = useState("");
  const [picked, setPicked] = useState(runningAppId);
  const [notice, setNotice] = useState<Result>();

  const refresh = useCallback(async () => {
    try {
      setState(await getState());
      setFailed("");
    } catch (error) {
      setFailed(String(error));
    }
  }, []);
  useEffect(() => {
    refresh();
    const listener = addEventListener(UPDATE_EVENT, refresh);
    const phone = addEventListener(PHONE_EVENT, refresh);
    return () => {
      removeEventListener(UPDATE_EVENT, listener);
      removeEventListener(PHONE_EVENT, phone);
    };
  }, [refresh]);

  if (!state) {
    return (
      <PanelSection>
        <PanelSectionRow>
          {failed ? <Field focusable label="The plugin backend is not responding" description={failed} /> : <Spinner />}
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const { settings, games, hardware } = state;
  const queued = games.filter((g) => g.status === "queued" || g.status === "working").length;
  const game = games.find((g) => g.appid === picked) ?? games.find((g) => g.appid === state.last) ?? games[0];
  const toggle = async (name: "auto_optimize" | "web_search" | "driver" | "updates", value: boolean) => {
    try {
      setState(await setToggle(name, value));
      if (name === "driver") syncDrivers();
    } catch (error) {
      setFailed(String(error));
    }
  };
  const act = async (action: Promise<Result>) => {
    try {
      const result = await action;
      setNotice(result);
    } catch (error) {
      setNotice({ ok: false, message: String(error) });
    }
    await refresh();
  };

  return (
    <>
      <LiveCheck />
      <PanelSection>
        <PanelSectionRow>
          <ToggleField
            label="Auto-Optimize Games"
            description={
              settings.ready
                ? [hardware.name, hardware.model === "generic" && hardware.gpu, hardware.refresh_hz && `${hardware.refresh_hz} Hz`].filter(Boolean).join(" · ")
                : "Add an API key below to start"
            }
            checked={settings.auto_optimize}
            onChange={(value) => toggle("auto_optimize", value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label="Use Live Web Search"
            checked={settings.web_search}
            onChange={(value) => toggle("web_search", value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label="Tune Graphics Driver"
            description="Driver options that fit the game, and a test of the graphics clock while you play"
            checked={settings.driver}
            onChange={(value) => toggle("driver", value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <FpsOverlay />
        </PanelSectionRow>
      </PanelSection>

      <ToolUpdates state={state} toggle={(value) => toggle("updates", value)} refresh={refresh} />

      <DriverInfo drivers={state.drivers} />

      <PanelSection title="Hidden Cores">
        {(state.cores?.findings ?? []).map((finding) => (
          <PanelSectionRow key={finding.label}>
            <Field
              focusable
              label={finding.label}
              description={finding.detail || undefined}
              bottomSeparator={finding.url ? "none" : "standard"}
            />
          </PanelSectionRow>
        ))}
        {(state.cores?.findings ?? [])
          .filter((finding, index, all) => finding.url && all.findIndex((item) => item.url === finding.url) === index)
          .map((finding) => (
            <PanelSectionRow key={finding.url}>
              <ButtonItem layout="below" onClick={() => Navigation.NavigateToExternalWeb(finding.url)}>
                {finding.url.includes("nv-uefi") ? "Open nv-uefi-unlocker on GitHub" : "Open bc250-cu-live-manager on GitHub"}
              </ButtonItem>
            </PanelSectionRow>
          ))}
      </PanelSection>

      <PanelSection title="Game">
        {game ? (
          <>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                disabled={!settings.ready}
                description={queued ? `${queued} ${queued === 1 ? "game" : "games"} in progress` : undefined}
                onClick={() => showModal(<PickGames games={games} describe={(g) => STATUS[g.status].text} onDone={(result) => act(Promise.resolve(result))} />)}
              >
                Choose Games to Optimize
              </ButtonItem>
            </PanelSectionRow>
            <PanelSectionRow>
              <DropdownItem
                layout="below"
                menuLabel="Select a game"
                rgOptions={games.map((g) => ({ data: g.appid, label: g.name }))}
                selectedOption={game.appid}
                onChange={(option) => {
                  setPicked(option.data);
                  setNotice(undefined);
                }}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <GameCard game={game} usable={state.driver_env} measuring={state.measuring.includes(game.appid)} problem={state.fps_problem} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                disabled={isActive(game.status) || !settings.ready}
                onClick={() => act(reoptimize(game.appid))}
              >
                {game.status === "optimized" ? "Re-Optimize Now" : "Optimize Now"}
              </ButtonItem>
            </PanelSectionRow>
            {game.status !== "new" && (
              <PanelSectionRow>
                <DropdownItem
                  layout="below"
                  label="Frame Generation"
                  description="Only change this if AutoOpt does not recognize your tool."
                  rgOptions={FRAMEGEN}
                  selectedOption={game.framegen ?? 0}
                  onChange={(option) => act(setFramegen(game.appid, option.data))}
                />
              </PanelSectionRow>
            )}
            {game.status !== "new" && (
              <PanelSectionRow>
                <DropdownItem
                  layout="below"
                  label="What Looks Wrong?"
                  description="AutoOpt cannot see the picture. Tell it, and it works on that. Keep your choice as long as it helps."
                  rgOptions={ARTIFACT}
                  selectedOption={game.artifact ?? 0}
                  onChange={(option) => act(setArtifact(game.appid, option.data))}
                />
              </PanelSectionRow>
            )}
            <PanelSectionRow>
              <ToggleField
                label="Console Smoothness"
                description="Your screen's refresh rate follows the game's FPS, so every frame stays equally long. It works together with Steam's Frame Limit and sets none of its own. Works at once, also with generated frames. Without frame generation, V-Sync on in the game's menu makes it smoothest."
                checked={!!game.pace}
                onChange={(value) => act(setPace(game.appid, value))}
              />
            </PanelSectionRow>
            {game.pace && (
              <PanelSectionRow>
                <DropdownItem
                  layout="below"
                  label="Smoothness Follows"
                  description={PACE_BY[game.pace_by ?? 0].text}
                  rgOptions={PACE_BY}
                  selectedOption={game.pace_by ?? 0}
                  onChange={(option) => act(setPaceBy(game.appid, option.data))}
                />
              </PanelSectionRow>
            )}
            {(!!game.paired?.length || game.pair === false) && (
              <PanelSectionRow>
                <ToggleField
                  label="MAKO Makes the Frames"
                  description="Apex Neural Rendering keeps the picture, and only its own frame generation is off. Switch frame generation off in the game's menu too."
                  checked={game.pair !== false}
                  onChange={(value) => act(setPair(game.appid, value))}
                />
              </PanelSectionRow>
            )}
            {game.status !== "new" && game.upgradable && settings.driver && (
              <PanelSectionRow>
                <DropdownItem
                  layout="below"
                  label={game.upgradable === "dlss" ? "Newest DLSS" : "FSR 4"}
                  description="Less ghosting, but fewer FPS. Automatic uses it only if there is speed to spare."
                  rgOptions={UPGRADE}
                  selectedOption={game.upgrade_choice ?? 0}
                  onChange={(option) => act(setUpgrade(game.appid, option.data))}
                />
              </PanelSectionRow>
            )}
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                disabled={!game.has_backup || game.status === "working"}
                onClick={() => act(restore(game.appid))}
              >
                Restore Original Backup
              </ButtonItem>
            </PanelSectionRow>
            {notice && (
              <PanelSectionRow>
                <Field focusable bottomSeparator="none">
                  <div style={{ color: notice.ok ? "#59bf40" : "#e35e5e" }}>{notice.message}</div>
                </Field>
              </PanelSectionRow>
            )}
            <MenuControl game={game} act={act} />
            <ChangeList key={game.appid} game={game} />
          </>
        ) : (
          <PanelSectionRow>
            <Field focusable label="No Steam games found yet" />
          </PanelSectionRow>
        )}
      </PanelSection>

      <KeySettings state={state} refresh={refresh} />
    </>
  );
}

export default definePlugin(() => {
  const stopWatching = watchGames();
  const stopLimit = watchLimit();
  const stopUpdates = watchUpdates();
  const listener = addEventListener<[record: GameRecord, toast: string]>(UPDATE_EVENT, (_record, toast) => {
    if (toast) toaster.toast({ title: "AutoOpt AI", body: toast });
    syncDrivers();
  });
  driverNews() // answers when the backend has looked at the drivers, so the launch options are checked after that
    .then((news) => news && toaster.toast({ title: "AutoOpt AI", body: news }))
    .catch((error) => console.error("[AutoOpt AI]", error))
    .finally(syncDrivers);
  return {
    name: "AutoOpt AI",
    titleView: <div className={staticClasses.Title}>AutoOpt AI</div>,
    content: <Content />,
    icon: <FaMagic />,
    onDismount() {
      stopWatching();
      stopLimit();
      stopUpdates();
      removeEventListener(UPDATE_EVENT, listener);
    },
  };
});
