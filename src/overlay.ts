import { findModuleExport } from "@decky/ui";

/** Steam's store behind the Performance tab of the Quick Access Menu. Undocumented, so any part may be missing. */
interface PerfStore {
  msgLimits?: { perf_overlay_is_standalone?: boolean };
  msgSettingsGlobal?: { perf_overlay_level?: number; perf_overlay_service_state?: number };
  SetPerfOverlayEnabled(on: boolean): void;
  SetPerfOverlayLevel(level: number): void;
}

const HIDDEN = 0;
const FPS_ONLY = 4; // "1" on Steam's Performance Overlay Level slider
const DISABLED = 1;

let searched = false;

function perfStore(): PerfStore | undefined {
  const known = () => (window as unknown as { SystemPerfStore?: PerfStore }).SystemPerfStore;
  if (!known() && !searched) {
    searched = true; // the search reads all of Steam's modules, so it runs once
    // Steam creates the store on first use. Get() does that and publishes it.
    findModuleExport((item) => typeof item?.prototype?.SetPerfOverlayLevel === "function")?.Get?.();
  }
  return known();
}

const switchedOff = (store: PerfStore) =>
  !store.msgLimits?.perf_overlay_is_standalone && store.msgSettingsGlobal?.perf_overlay_service_state === DISABLED;

/** Whether Steam shows its performance overlay. Undefined if Steam does not tell. */
export function overlayShown(): boolean | undefined {
  try {
    const store = perfStore();
    if (!store?.msgSettingsGlobal) return undefined;
    return (store.msgSettingsGlobal.perf_overlay_level ?? HIDDEN) !== HIDDEN && !switchedOff(store);
  } catch (error) {
    console.error("[AutoOpt AI]", error);
    return undefined;
  }
}

/** Returns whether Steam confirmed the change. A more detailed level chosen by the user is kept. */
export async function showOverlay(on: boolean): Promise<boolean> {
  try {
    const store = perfStore();
    if (!store) return false;
    if (on && switchedOff(store)) store.SetPerfOverlayEnabled(true);
    if (!on || !store.msgSettingsGlobal?.perf_overlay_level) store.SetPerfOverlayLevel(on ? FPS_ONLY : HIDDEN);
  } catch (error) {
    console.error("[AutoOpt AI]", error);
    return false;
  }
  for (let tries = 0; tries < 20 && overlayShown() !== on; tries++) await new Promise((resolve) => setTimeout(resolve, 100));
  return overlayShown() === on;
}

/** Steam may say "on" without having told the program that draws the counter. Off and on again makes it say so once more. */
export async function renewOverlay(): Promise<void> {
  const level = perfStore()?.msgSettingsGlobal?.perf_overlay_level || FPS_ONLY;
  await showOverlay(false);
  perfStore()?.SetPerfOverlayLevel(level);
  await new Promise((resolve) => setTimeout(resolve, 1000));
}
