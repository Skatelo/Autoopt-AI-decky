import { addEventListener, removeEventListener } from "@decky/api";
import { DialogButton, Focusable, ModalRoot } from "@decky/ui";
import qrcode from "qrcode-generator";
import { useEffect, useState } from "react";

import { PHONE_EVENT, PhoneState, phoneStart, phoneStop } from "./api";

/** Dark modules as one SVG path, on the white border that scanners need. */
function QrCode({ text, size }: { text: string; size: number }) {
  const code = qrcode(0, "M");
  code.addData(text);
  code.make();
  const count = code.getModuleCount();
  let path = "";
  for (let y = 0; y < count; y++)
    for (let x = 0; x < count; x++) if (code.isDark(y, x)) path += `M${x + 4} ${y + 4}h1v1h-1z`;
  return (
    <svg width={size} height={size} viewBox={`0 0 ${count + 8} ${count + 8}`} shapeRendering="crispEdges" style={{ flexShrink: 0 }}>
      <rect width="100%" height="100%" fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}

const TEXT: Record<PhoneState, string> = {
  opening: "Opening…",
  waiting: "Waiting for your phone…",
  testing: "Keys saved. Testing them now. A busy AI service can take a minute or two…",
  failed: "",
  done: "",
  closed: "",
};
const COLOR: Partial<Record<PhoneState, string>> = { done: "#59bf40", failed: "#e35e5e", closed: "#e35e5e" };

/** The link works only while this window is open. */
export function PhoneModal({ closeModal }: { closeModal?: () => void }) {
  const [url, setUrl] = useState("");
  const [status, setStatus] = useState<{ state: PhoneState; message: string }>({ state: "opening", message: "" });

  useEffect(() => {
    const listener = addEventListener<[state: PhoneState, message: string]>(PHONE_EVENT, (state, message) =>
      setStatus({ state, message }),
    );
    const started = phoneStart();
    started
      .then((page) => {
        setUrl(page.url);
        setStatus({ state: page.ok ? "waiting" : "closed", message: page.message });
      })
      .catch((error) => setStatus({ state: "closed", message: String(error) }));
    return () => {
      removeEventListener(PHONE_EVENT, listener);
      // Only this window's link, also when the window closes while the page is still opening.
      started.then((page) => (page.url ? phoneStop(page.url) : undefined)).catch(() => {});
    };
  }, []);

  const over = status.state === "done" || status.state === "closed";
  return (
    <ModalRoot closeModal={closeModal} onCancel={closeModal}>
      <div style={{ display: "flex", gap: 24, alignItems: "center" }}>
        {url && !over && <QrCode text={url} size={230} />}
        <div style={{ flex: 1, minWidth: 0, lineHeight: 1.5, overflowWrap: "anywhere" }}>
          <div style={{ fontSize: 20, fontWeight: 700, marginBottom: 8 }}>Enter API keys on your phone</div>
          {url && !over && (
            <>
              <div>Connect the phone to the same Wi-Fi, then scan the code or open this link:</div>
              <div style={{ margin: "8px 0", fontSize: 18, fontWeight: 700 }}>{url}</div>
              <div style={{ fontSize: 13, opacity: 0.8 }}>
                Keep this window open. Use a network you trust, because the page is not encrypted.
              </div>
            </>
          )}
          <div style={{ marginTop: 12, fontWeight: 600, color: COLOR[status.state] ?? "#66c0f4" }}>
            {status.message || TEXT[status.state]}
          </div>
        </div>
      </div>
      <Focusable style={{ marginTop: 16 }}>
        <DialogButton onClick={() => closeModal?.()}>{status.state === "done" ? "Done" : "Close"}</DialogButton>
      </Focusable>
    </ModalRoot>
  );
}
