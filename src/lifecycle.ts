import { gameClosed, gameStarting, launchFinished } from "./api";

interface Unregisterable {
  unregister: () => void;
}

/** The parts of Steam's undocumented client API used here. Any of them may be missing. */
interface SteamClientSubset {
  Apps?: {
    RegisterForGameActionStart?: (cb: (actionId: number, appId: string, action: string) => void) => Unregisterable;
    RegisterForGameActionEnd?: (cb: (actionId: number) => void) => Unregisterable;
  };
  GameSessions?: {
    RegisterForAppLifetimeNotifications?: (
      cb: (event: { unAppID: number; bRunning: boolean }) => void,
    ) => Unregisterable;
  };
}

const report = (error: unknown) => console.error("[AutoOpt AI]", error);

/** For non-Steam games, a launch carries the 64-bit game ID, which holds the AppID in its upper half. */
export function toAppId(id: string | number): string {
  try {
    const value = BigInt(id);
    // Steam may also report the 32-bit ID of a non-Steam game as a negative number.
    return (value > 0xffffffffn ? value >> 32n : BigInt.asUintN(32, value)).toString();
  } catch {
    return String(id);
  }
}

/**
 * Tell the backend when a game closes.
 *
 * Steam's "game action" is the launch itself, so RegisterForGameActionEnd fires once the game has
 * started. The backend then watches the process. The lifetime notification reports the real exit.
 * Either path alone is enough; the backend ignores duplicates.
 */
export function watchGames(): () => void {
  const client = (window as unknown as { SteamClient?: SteamClientSubset }).SteamClient;
  const launches = new Map<number, string>();
  const hooks: (Unregisterable | undefined)[] = [];
  const hook = (register: () => Unregisterable | undefined) => {
    try {
      hooks.push(register());
    } catch (error) {
      report(error);
    }
  };

  hook(() =>
    client?.Apps?.RegisterForGameActionStart?.((actionId, appId, action) => {
      if (action !== "LaunchApp") return;
      launches.set(actionId, toAppId(appId));
      gameStarting(toAppId(appId)).catch(report);
    }),
  );
  hook(() =>
    client?.Apps?.RegisterForGameActionEnd?.((actionId) => {
      const appId = launches.get(actionId);
      launches.delete(actionId);
      if (appId) launchFinished(appId).catch(report);
    }),
  );
  hook(() =>
    client?.GameSessions?.RegisterForAppLifetimeNotifications?.((event) => {
      if (!event.bRunning && event.unAppID) gameClosed(toAppId(event.unAppID)).catch(report);
    }),
  );

  return () => hooks.forEach((item) => item?.unregister());
}
