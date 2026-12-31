import { DialogButton, Field, Focusable, ModalRoot, ToggleField } from "@decky/ui";
import { useState } from "react";

import { GameRecord, Result, optimizeGames } from "./api";

interface Props {
  games: GameRecord[];
  describe: (game: GameRecord) => string;
  onDone: (result: Result) => void;
  closeModal?: () => void;
}

/** Choose any number of installed games. None of them has to be started. */
export function PickGames({ games, describe, onDone, closeModal }: Props) {
  const [chosen, setChosen] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const open = games.filter((game) => game.status !== "optimized" && game.status !== "restored").map((game) => game.appid);
  const start = async () => {
    setBusy(true);
    try {
      onDone(await optimizeGames(chosen));
    } catch (error) {
      onDone({ ok: false, message: String(error) });
    }
    closeModal?.();
  };
  return (
    <ModalRoot closeModal={closeModal} onCancel={closeModal}>
      <div style={{ fontSize: 20, fontWeight: 700 }}>Choose games to optimize</div>
      <div style={{ margin: "4px 0 12px", fontSize: 13, opacity: 0.8 }}>
        They stay closed. Each game takes up to two minutes and one or two requests to your AI provider. If its daily limit is reached, AutoOpt continues with the rest by itself later.
      </div>
      <Focusable style={{ display: "flex", gap: 8, marginBottom: 8 }}>
        <DialogButton disabled={busy || !chosen.length} onClick={start}>
          {chosen.length ? `Optimize ${chosen.length} ${chosen.length === 1 ? "Game" : "Games"}` : "Optimize"}
        </DialogButton>
        <DialogButton disabled={busy} onClick={() => setChosen(chosen.length ? [] : open)}>
          {chosen.length ? "Clear" : "Select All Not Optimized"}
        </DialogButton>
      </Focusable>
      {games.map((game) => (
        <ToggleField
          key={game.appid}
          label={game.name}
          description={describe(game)}
          checked={chosen.includes(game.appid)}
          onChange={(on) => setChosen((list) => (on ? [...list, game.appid] : list.filter((appid) => appid !== game.appid)))}
        />
      ))}
      {!games.length && <Field focusable label="No games found" />}
    </ModalRoot>
  );
}
