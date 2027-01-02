import { steamLimit } from "./api";

/** Steam's settings behind the Performance tab. Undocumented, so any part may be missing. */
interface ClientSettings {
  gamescope_enable_app_target_framerate?: boolean;
  gamescope_app_target_framerate?: number;
  gamescope_disable_framelimit?: boolean;
  gamescope_display_refresh_rate?: number;
}

/**
 * What the player set there: FPS, and whether they are a limit. With "Disable Frame Limit", Steam offers a refresh rate instead.
 * 0: nothing. -1: this Steam version does not tell.
 */
export function readLimit(): [fps: number, limits: boolean] {
  const settings = (window as unknown as { settingsStore?: { clientSettings?: ClientSettings } }).settingsStore?.clientSettings;
  if (typeof settings?.gamescope_enable_app_target_framerate !== "boolean") return [-1, false];
  if (!settings.gamescope_enable_app_target_framerate) return [0, false];
  const limits = !settings.gamescope_disable_framelimit;
  const fps = (limits ? settings.gamescope_app_target_framerate : settings.gamescope_display_refresh_rate) ?? 0;
  return fps >= 0 && fps < 1000 ? [Math.round(fps), limits] : [-1, false];
}

/** Tell the backend at the start and after every change. Steam's per-game profiles change it too. */
export function watchLimit(): () => void {
  let told = "";
  const look = async () => {
    try {
      const limit = readLimit();
      const now = String(limit);
      if (now === told) return;
      told = now;
      await steamLimit(...limit);
    } catch (error) {
      told = ""; // once more at the next look
      console.error("[AutoOpt AI]", error);
    }
  };
  look();
  const timer = setInterval(look, 1000);
  return () => clearInterval(timer);
}
