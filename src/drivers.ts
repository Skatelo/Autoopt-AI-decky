import { driverJobs, driverOptions, driverWritten } from "./api";

interface Details {
  strLaunchOptions?: string;
}

/** Undocumented parts of Steam's UI. Any of them may be missing. */
interface SteamWindow {
  SteamClient?: {
    Apps?: {
      SetAppLaunchOptions?: (appid: number, options: string) => void;
      RegisterForAppDetails?: (appid: number, cb: (details?: Details) => void) => { unregister: () => void };
    };
  };
}

/** The launch options as Steam has them now, or undefined if Steam does not say. `wanted`: wait for exactly this text. */
function read(appid: number, wanted?: string): Promise<string | undefined> {
  return new Promise((resolve) => {
    let latest: string | undefined;
    let hook: { unregister: () => void } | undefined;
    let over = false;
    const finish = () => {
      if (over) return;
      over = true;
      clearTimeout(timer);
      // Steam may answer while it is still registering, before there is anything to unregister.
      setTimeout(() => hook?.unregister(), 0);
      resolve(latest);
    };
    const timer = setTimeout(finish, 5000);
    try {
      hook = (window as unknown as SteamWindow).SteamClient?.Apps?.RegisterForAppDetails?.(appid, (details) => {
        // Without this field the options are unknown, not empty: writing then could delete the player's own ones.
        if (typeof details?.strLaunchOptions !== "string") return;
        latest = details.strLaunchOptions;
        if (wanted === undefined || latest.trim() === wanted.trim()) finish();
      });
    } catch {
      finish();
    }
  });
}

async function apply(): Promise<void> {
  const apps = (window as unknown as SteamWindow).SteamClient?.Apps;
  if (!apps?.SetAppLaunchOptions) return;
  for (const id of await driverJobs()) {
    const appid = Number(id);
    const current = await read(appid);
    if (current === undefined) continue;
    const wanted = await driverOptions(id, current);
    if (wanted.trim() !== current.trim()) apps.SetAppLaunchOptions(appid, wanted);
    await driverWritten(id, (await read(appid, wanted)) ?? "");
  }
}

let queue: Promise<void> = Promise.resolve();
let waiting = false;

/** Bring the launch options in line with the backend. One run at a time; calls during a run cause one more. */
export function syncDrivers(): void {
  if (waiting) return;
  waiting = true;
  queue = queue
    .then(() => {
      waiting = false;
      return apply();
    })
    .catch((error) => console.error("[AutoOpt AI]", error));
}
