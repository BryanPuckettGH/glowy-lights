// The window behind "Check for updates". It also comes by itself when somebody opens
// the app and there is a new version, see offerUpdate(). This file is the same in all our
// apps: whatever differs between them comes in as `UpdateApp`, and the words
// come from strings, in the language of Steam.
import { ConfirmModal, Focusable, showModal } from "@decky/ui";
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { Funny } from "./funny";
import { T } from "./strings";

export type Change = { version: string; date?: string; changes: string[] };
export type Found = { latest: string | null; available: boolean; error: string | null; changes?: Change[] };
export type UpdateApp = {
  name: string;
  /** The version these screens belong to. */
  version: string;
  logo: ReactNode;
  accent: string;
  accentSoft: string;
  /** Everything up to this version, newest first. Shown when there is nothing new. */
  history: Change[];
  /** Asks GitHub now. `changes` holds only the versions that are newer than this one. */
  check: () => Promise<Found>;
  /** Downloads the update and hands it to Decky. Returns what went wrong, or null. */
  install: () => Promise<string | null>;
  /** The sentence for an error of `check`. */
  explain: (error: string) => string;
  /** Somebody chose "Skip this version". */
  onSkip?: () => void;
};

const W = T.updateWindow;

const FIRST = 0; // Steam's number for "start at the top of the list"

const DAY_MS = 24 * 3600 * 1000;

/** What somebody said to a new version, kept by Steam for each app. */
type Said = { skipped?: string; asked?: number; offered?: string };
const key = (name: string) => `update-window:${name}`;
const said = (name: string): Said => {
  try {
    return JSON.parse(localStorage.getItem(key(name)) ?? "{}");
  } catch {
    return {};
  }
};
const note = (name: string, more: Said) => {
  try {
    localStorage.setItem(key(name), JSON.stringify({ ...said(name), ...more }));
  } catch (e) {
    console.warn(`${name}: could not remember the answer about the update`, e);
  }
};

export const isSkipped = (name: string, version: string | null) => version !== null && said(name).skipped === version;

const CSS = `
.lu { color: #fff; }
.lu-top { display: flex; align-items: center; gap: 14px; margin-bottom: 14px; }
.lu-head { font-size: 19px; font-weight: 700; line-height: 1.25; }
.lu-dim { font-size: 13px; line-height: 1.4; color: rgba(255,255,255,.62); }
.lu-versions { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
.lu-versions > div { flex: 1; padding: 8px 14px; border-radius: 10px; background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,.08); }
.lu-versions > div.new { background: var(--lu-soft); border-color: var(--lu); }
.lu-versions b { display: block; font-size: 20px; font-variant-numeric: tabular-nums; }
.lu-versions .new b { color: var(--lu); }
.lu-label { font-size: 11px; letter-spacing: .06em; text-transform: uppercase; color: rgba(255,255,255,.62); margin-bottom: 6px; }
.lu-list { max-height: 30vh; overflow-y: auto; padding: 4px 8px; border-radius: 10px; background: rgba(0,0,0,.22); }
/* While there is more to scroll to, the bottom fades out. Without scrolling there is no animation, so no fade. */
@property --lu-more { syntax: "<length>"; inherits: false; initial-value: 0px; }
@keyframes lu-more { from { --lu-more: 40px; } to { --lu-more: 0px; } }
.lu-list { mask-image: linear-gradient(#000 calc(100% - var(--lu-more)), #0002); animation: lu-more linear both; animation-timeline: scroll(self); animation-range: calc(100% - 40px) 100%; }
.lu-version { display: inline-block; font-size: 13px; font-weight: 700; color: var(--lu); padding: 8px 8px 2px; }
.lu-line { display: flex; gap: 10px; font-size: 14px; line-height: 1.4; padding: 5px 8px; border-radius: 6px; }
.lu-line::before { content: "•"; color: var(--lu); }
.lu-line.gpfocus { background: rgba(255,255,255,.12); outline: 2px solid #fff; outline-offset: -2px; }
/* With Steam's larger text the screen is only about 427 px high. */
@media (max-height: 480px) {
  .lu-top, .lu-versions { margin-bottom: 8px; }
  .lu-versions > div { display: flex; align-items: baseline; justify-content: space-between; padding: 3px 14px; }
  .lu-versions b { font-size: 17px; }
  .lu-list { max-height: 27vh; }
}
`;

/** Every line can be selected, so the list scrolls with the controller as well as by touch. */
const Changes = ({ list }: { list: Change[] }) => (
  <Focusable className="lu-list" flow-children="column" navEntryPreferPosition={FIRST}>
    {list.map((v) => (
      <div key={v.version}>
        <div className="lu-version">{v.version}</div>
        {v.changes.map((text) => (
          <Focusable
            key={text}
            className="lu-line"
            noFocusRing
            onActivate={() => undefined}
            onGamepadFocus={(e) => (e.currentTarget as HTMLElement | null)?.scrollIntoView?.({ block: "center" })}
          >
            {text}
          </Focusable>
        ))}
      </div>
    ))}
  </Focusable>
);

/** Steam hands `closeModal` to whatever is shown in a pop-up; `close` is ours, in case it does not. */
function UpdateWindow({ app, known, closeModal, close }: { app: UpdateApp; known?: Found; closeModal?: () => void; close: () => void }) {
  const [found, setFound] = useState<Found | null>(known ?? null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const open = useRef(true);
  const leave = closeModal ?? close;
  const look = async () => {
    setFound(null);
    let result: Found;
    try {
      result = await app.check();
    } catch (e) {
      console.error(`${app.name}: checking for updates failed`, e);
      result = { latest: null, available: false, error: "offline" };
    }
    if (open.current) setFound(result);
  };
  useEffect(() => {
    open.current = true;
    if (!known) void look();
    return () => {
      open.current = false;
    };
  }, []);
  const update = async () => {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    let wrong: string | null;
    try {
      wrong = await app.install();
    } catch (e) {
      console.error(`${app.name}: update failed`, e);
      wrong = app.explain("failed");
    }
    if (!open.current) return;
    setBusy(false);
    if (wrong) setProblem(wrong);
    else leave(); // Decky's own window takes over
  };
  const skip = () => {
    if (busy || !found?.latest) return;
    note(app.name, { skipped: found.latest });
    app.onSkip?.();
    leave();
  };

  const ready = !!found?.available && !!found.latest;
  const failed = !!found && !ready && !!found.error;
  const list = ready ? (found.changes ?? []) : app.history;
  const head = !found ? W.looking : ready ? W.found : failed ? W.problem : W.newest;
  return (
    <ConfirmModal
      strTitle={W.title}
      bAlertDialog={!ready && !failed}
      bOKDisabled={busy}
      strOKButtonText={ready ? (busy ? W.busy : W.update(found.latest ?? "")) : failed ? W.again : W.close}
      strMiddleButtonText={ready ? W.skip : undefined}
      bMiddleDisabled={busy}
      onMiddleButton={skip}
      strCancelButtonText={ready ? W.later : W.close}
      onOK={() => (ready ? void update() : failed ? void look() : leave())}
      onCancel={leave}
      closeModal={() => undefined}
    >
      <Focusable
        className="lu"
        style={{ "--lu": app.accent, "--lu-soft": app.accentSoft } as CSSProperties}
        {...(ready && { onSecondaryButton: () => void update(), onSecondaryActionDescription: W.updateKey })}
      >
        <style>{CSS}</style>
        <div className="lu-top">
          {app.logo}
          <div>
            <div className="lu-head">{head}</div>
            <div className="lu-dim">{failed ? app.explain(found.error ?? "") : ready ? W.kept : `${app.name} ${app.version}`}</div>
          </div>
        </div>
        {ready && (
          <div className="lu-versions">
            <div>
              <span className="lu-dim">{W.have}</span>
              <b>{app.version}</b>
            </div>
            <div className="new">
              <span className="lu-dim">{W.get}</span>
              <b>{found.latest}</b>
            </div>
          </div>
        )}
        {found && !failed && (
          <>
            <div className="lu-label">{ready ? W.changed : W.before}</div>
            {list.length ? <Changes list={list} /> : <div className="lu-dim">{W.noList}</div>}
          </>
        )}
        {ready && <div className="lu-dim" style={{ marginTop: 10 }}>{busy ? <Funny /> : W.choices}</div>}
        {problem && <div className="lu-dim" style={{ color: "#ffa64d", marginTop: 10 }}>{problem}</div>}
      </Focusable>
    </ConfirmModal>
  );
}

/** `known`: what was found already. Without it the window looks by itself. */
export function openUpdateWindow(app: UpdateApp, known?: Found) {
  const modal: { Close: () => void } = showModal(<UpdateWindow app={app} known={known} close={() => modal.Close()} />, window, { strTitle: W.title });
}

/** Opens the window by itself, for somebody who has just opened the app while `latest` is
 * there. Not for a version they skipped, and at most once a day for the same version. A newer
 * one is offered at once: yesterday's "Later" was not about that one.
 * `still`: is the app still open, after GitHub was asked for the list of changes? */
export async function offerUpdate(app: UpdateApp, latest: string, still: () => boolean) {
  const quiet = (version: string) => {
    const since = Date.now() - (said(app.name).asked ?? 0);
    return isSkipped(app.name, version) || (said(app.name).offered === version && since >= 0 && since < DAY_MS);
  };
  if (quiet(latest)) return;
  try {
    const found = await app.check();
    if (!found.available || !found.latest || quiet(found.latest) || !still()) return;
    note(app.name, { asked: Date.now(), offered: found.latest });
    openUpdateWindow(app, found);
  } catch (e) {
    console.warn(`${app.name}: could not offer the update`, e);
  }
}
