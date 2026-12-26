// The funny lines while an update is being installed. Decky installs, and its own window shows
// the progress with dry words such as "Uninstalling previous copy". Decky hands those words
// around as an event that everybody may listen to and pass on, so ours go into the same window
// right after its own. Nothing of Decky is changed: if a later version works in another way,
// its own words simply stay. This file is the same in all our apps.
//
// Never a joke about something that went wrong: when nothing happens for a while, or the new
// version isn't there afterwards, it says so in plain words.
import { ConfirmModal, showModal } from "@decky/ui";
import { useEffect, useState } from "react";
import { T } from "./strings";

const W = T.updateWindow;
const LINE_MS = 1800;            // long enough to read one
const SLOW_MS = 20_000;          // without a sign from Decky
const GIVE_UP_MS = 90_000;
const ARRIVE_MS = 25_000;        // for the new page, after Decky says it is done
const FORGET_MS = 15 * 60_000;   // for "Update" in Decky's window, which may never be pressed

let next = Math.floor(Math.random() * W.funny.length);
/** The next line. Each comes once before any comes again, also from one window to the other. */
const joke = () => W.funny[next++ % W.funny.length];

/** Another funny line every two seconds, for our own window while it downloads. */
export function Funny() {
  const [line, setLine] = useState(joke);
  useEffect(() => {
    const timer = setInterval(() => setLine(joke()), LINE_MS);
    return () => clearInterval(timer);
  }, []);
  return <>{line}</>;
}

type Listener = (...args: any[]) => unknown;
/** What Decky's connection to its backend offers. Not an official plugin API. */
export type DeckyEvents = {
  addEventListener?: (event: string, listener: Listener) => unknown;
  removeEventListener?: (event: string, listener: Listener) => void;
  eventListeners?: Map<string, Set<Listener>>;
};
const START = "loader/plugin_download_start";
const INFO = "loader/plugin_download_info";
const FINISH = "loader/plugin_download_finish";

function sayStuck(name: string) {
  const modal: { Close: () => void } = showModal(
    <ConfirmModal strTitle={W.stuckTitle} bAlertDialog strOKButtonText={W.close} onOK={() => modal.Close()} onCancel={() => modal.Close()}>
      {W.stuck(name)}
    </ConfirmModal>,
    window,
  );
}

let forget: (() => void) | undefined;

/** To be called right before Decky is asked to install `name`. It outlives the page that called
 * it, because Decky removes that one in the middle. `there`: is the new version in Decky's list?
 * Gives a way to call it off, in case Decky could not even be asked. */
export function tellJokes(decky: DeckyEvents, name: string, there: () => boolean): () => void {
  forget?.();
  if (!decky.addEventListener || !decky.removeEventListener) return () => undefined;
  let percent = 0;
  let line = "";
  let heard = 0;
  let changed = 0;
  let timer: ReturnType<typeof setInterval> | undefined;

  const show = () => {
    // A copy, because the window can go away while it is being told.
    for (const tell of [...(decky.eventListeners?.get(INFO) ?? [])]) {
      if (tell === info) continue;
      try {
        void Promise.resolve(tell(percent, line, {})).catch(() => undefined);
      } catch {
        // Decky's own words stay.
      }
    }
  };
  const stop = () => {
    clearInterval(timer);
    clearTimeout(idle);
    decky.removeEventListener?.(START, start);
    decky.removeEventListener?.(INFO, info);
    decky.removeEventListener?.(FINISH, finish);
    if (forget === stop) forget = undefined;
  };
  const tick = () => {
    const now = Date.now();
    if (now - heard > GIVE_UP_MS) {
      stop();
      if (!there()) sayStuck(name);
    } else if (now - heard > SLOW_MS) {
      if (line === W.slow) return;
      line = W.slow;
      show();
    } else if (now - changed >= LINE_MS) {
      line = joke();
      changed = now;
      show();
    }
  };
  const start = (which: string) => {
    if (which !== name) return;            // some other plugin: not our business
    clearTimeout(idle);
    clearInterval(timer);
    heard = changed = Date.now();
    line = joke();
    timer = setInterval(tick, 300);
  };
  const info = (now: number) => {
    if (timer === undefined) return;
    percent = now;
    heard = Date.now();
    if (line === W.slow) line = joke();
    void Promise.resolve().then(show);     // after Decky's window has put its own words there
  };
  const finish = (which: string) => {
    if (which !== name || timer === undefined) return;
    stop();
    const until = Date.now() + ARRIVE_MS;
    const look = setInterval(() => {
      const arrived = there();
      if (!arrived && Date.now() < until) return;
      clearInterval(look);
      if (!arrived) sayStuck(name);
    }, 1000);
  };
  const idle = setTimeout(stop, FORGET_MS);
  decky.addEventListener(START, start);
  decky.addEventListener(INFO, info);
  decky.addEventListener(FINISH, finish);
  forget = stop;
  return stop;
}
