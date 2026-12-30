import { TextField, TextFieldProps } from "@decky/ui";
import { useEffect, useRef } from "react";

type Props = Omit<TextFieldProps, "onChange" | "value"> & {
  value: string;
  onText: (text: string) => void;
  /** Also accept a paste that reaches the panel while no text field has focus. */
  catchPaste?: boolean;
};

const isInput = (node?: Element | null) => node?.tagName === "INPUT" || node?.tagName === "TEXTAREA";

/**
 * A TextField that keeps pasted text.
 *
 * The SteamOS on-screen keyboard pastes below React: the value changes without a change event, and the next
 * render puts the old text back. So the real input is watched as well. The approach comes from TextEntry in
 * https://github.com/danielcamilo1/decky-add-non-steam-games (BSD-3-Clause).
 */
export function PasteField({ value, onText, catchPaste, ...field }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const latest = useRef({ value, onText });
  latest.current = { value, onText };

  useEffect(() => {
    const root = box.current;
    if (!root) return;
    const panel = root.ownerDocument; // plugin code runs in a different window than the panel
    const commit = (text: string) => {
      if (text === latest.current.value) return;
      latest.current.value = text;
      latest.current.onText(text);
    };
    const sync = () => {
      const input = root.querySelector("input");
      if (input) commit(input.value);
    };
    // If the inserted text did not stay in the input, the event holds the only copy.
    const inserted = (text?: string | null) => {
      const before = latest.current.value;
      setTimeout(() => {
        sync();
        if (text?.trim() && latest.current.value === before) commit(text.trim());
      }, 50);
    };
    const onPaste = (event: ClipboardEvent) => {
      const mine = root.contains(event.target as Node) || (catchPaste && !isInput(panel.activeElement));
      if (mine) inserted(event.clipboardData?.getData("text/plain"));
    };
    const onBeforeInput = (event: InputEvent) => {
      if ((event.data?.length ?? 0) > 1) inserted(event.data); // more than one character is a paste
    };

    panel.addEventListener("paste", onPaste, true);
    root.addEventListener("beforeinput", onBeforeInput);
    const poll = setInterval(sync, 400); // some pastes fire no event at all
    return () => {
      panel.removeEventListener("paste", onPaste, true);
      root.removeEventListener("beforeinput", onBeforeInput);
      clearInterval(poll);
    };
  }, [catchPaste]);

  return (
    <div ref={box}>
      <TextField {...field} value={value} onChange={(event) => onText(event.target.value)} />
    </div>
  );
}
