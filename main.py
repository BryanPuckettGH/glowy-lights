"""Glowy Lights: stick lights and startup movies for the Legion Go and other handhelds,
and the back buttons, until Remappy Buttons has taken them over (handover.py).

This file connects Decky, the panel and py_modules/glowy. The lights run in a thread
of their own (engine.py), so nothing here can make them stutter.
"""

import asyncio
import copy
import functools
import os
import secrets
import time
from collections import deque

import decky
from glowy import check, colors, counter, devices, gear, goodbye, handover, hw, options, pages, rename, report, settings as cfg, system, update
from glowy.backups import Backups
from glowy.cells import Cells
from glowy.controls import OTHER, UNSURE, Controls
from glowy.engine import Engine
from glowy.gamepad import Gamepad
from glowy.headset import Headset
from glowy.kidmode import KidMode
from glowy.movies import KEEP, MINE, Movies, kind, title
from glowy.pad import BACK, JOBS, Pad, job_command
from glowy.phone import Phone
from glowy.plumber import MORE, Plumber
from glowy.reconnect import Reconnect
from glowy.rumble import Rumble
from glowy.sound import Listener

goodbye.patch()         # or Decky would stop this app before it has put anything back

NAME, OLD_NAME = update.OURS.name, update.OURS.old      # Decky may still know this copy by the old one, see rename.py
STEAMY, REMAPPY = update.APPS["steamy"], update.APPS["remappy"]
HOME = decky.DECKY_USER_HOME
VERSION = getattr(decky, "DECKY_PLUGIN_VERSION", "?")
WATCH_S = 5
COUNT_AGAIN_S = 3600    # how often it is tried to count the model, without internet
LOOK_AGAIN = 12         # times that, until the back buttons are looked at again
CELLS_S, PANEL_S = 60, 10      # how often the controllers' batteries are read while the panel is closed; how long it counts as open
AGAIN_S = (1.5, 4)      # after waking the controllers can go and come back twice within four seconds
ASK_S = 1               # after InputPlumber was started again
LATE_S = 7              # those of a ROG Ally come back at any time and give no sign, so once more
SIDE_TEST = {**check.shown("#ff0000"), "color_right": "#0000ff", "right_allowed": True}


def parents_only(refused):
    """For everything that changes a choice: with Kid Mode on it answers `refused`."""
    def wrap(call):
        @functools.wraps(call)
        async def guarded(self, *args, **kw):
            if self._locked():
                return refused
            if self._kid_mode():
                self.kid.touch()
            return await call(self, *args, **kw)
        return guarded
    return wrap


class Plugin:
    waits = True            # until no other copy of this app is on, and the settings are where they belong

    # ------------------------------------------------------------ start / stop
    async def _main(self):
        self.starting_over, self.events = asyncio.Lock(), deque(maxlen=200)
        shared = os.path.join(decky.DECKY_HOME, "settings")
        await rename.alone(decky.DECKY_HOME, decky.DECKY_PLUGIN_NAME, NAME, OLD_NAME, [KidMode(shared).path, os.path.join(shared, devices.PICKED)])
        self.kept = await asyncio.to_thread(rename.folder, decky.DECKY_PLUGIN_SETTINGS_DIR, NAME, OLD_NAME)
        self.runtime = await asyncio.to_thread(rename.folder, decky.DECKY_PLUGIN_RUNTIME_DIR, NAME, OLD_NAME, move=True)
        await self._start()
        self.waits = False

    async def _start(self):
        self.s = hw.Sys(log=decky.logger.warning)
        self.info = system.device(self.s)
        self.picked = devices.Picked(os.path.join(decky.DECKY_HOME, "settings"), self.s.read)
        self.pick = self.picked.get()
        self.device = devices.detect(self.s.read, self.pick)
        self.gear, self.fits = gear.of(self.device), True
        if self.device["by_hand"]:
            self.gear, self.fits = gear.for_picked(self.gear, self.s)
        self.settings = cfg.load(self._settings_file())
        self.plugins = await asyncio.to_thread(rename.installed, decky.DECKY_HOME)
        if self.settings["moved"] is None and await asyncio.to_thread(self._heir_ready):      # it came while this app was off
            self._move_out()
        self.supported = self.device["id"] is not None      # False: nobody has described it, so only what every handheld has
        self.model = self.info["model"] or "?"
        self.game = {"appid": None, "name": None}
        self.update = {"latest": None, "at": None}
        self.for_heir, self.heir_out = bool(self.gear.back or self.gear.controls), False
        self.rivals = []
        self.sender = Pad(self.s, decky.logger.warning)
        self.movies = Movies(HOME, os.path.join(decky.DECKY_PLUGIN_DIR, "movies"), self.runtime,
                             os.path.join(self.kept, "my-movies"), system.is_steamos(self.s))
        self.kid = KidMode(os.path.join(decky.DECKY_HOME, "settings"))
        self.backups = Backups(NAME, self.info["model"], HOME, old=OLD_NAME)
        self.phone = Phone(self.movies.incoming, self._from_phone, decky.logger.info)
        self.rings = gear.make_rings(self.gear, self.s, os.path.join(self.runtime, "lights-before.json"), self.sender.send, decky.logger.warning)
        self.rings.go(self._way("lights"))
        rumble = Rumble(self.s, decky.logger.info, *(self.gear.rumble or ()))
        reads = {"lenovo": Pad, "gamepad": Gamepad}.get(self.gear.reads)
        self.engine = Engine(self.s, self.rings, Listener(HOME, decky.logger.warning), rumble,
                             reads and reads(self.s, decky.logger.info), decky.logger.error)
        self.cells = Cells(self.s, decky.logger.info)
        self.engine.cells_low = self.cells.low
        self.cells_at = self.seen_at = -1e9
        self._ask_steamy()
        self._controllers()
        self.headset = Headset(HOME, os.path.join(self.runtime, "headset-before.json"), decky.logger.info)
        self.ears = Listener(HOME, decky.logger.warning)      # only for the microphone test
        self.ears_until = 0.0
        self.stopping = False
        self.buttons_lock, self.pad_lock = asyncio.Lock(), asyncio.Lock()
        self._event("started", version=VERSION, handheld=self.device["name"], **self.info)
        self.task = None
        await asyncio.to_thread(self.rings.find, True)
        self._configure()
        self.engine.start()
        await self._movie_at_start()
        self.task = asyncio.get_running_loop().create_task(self._watch())

    def _controllers(self):
        """All that has to do with the buttons, the vibration and the touchpad. Not much, once Remappy Buttons has them."""
        gone = self.settings["moved"] is not None
        if gone:
            self.gear = gear.without_buttons(self.gear)
        self.controls = Controls(self.s, self.gear.controls, self.gear.usb)
        self.reconnect = Reconnect(self.s, "/sys/bus/hid/devices/*:17EF:61E*/rumble_intensity" if self.gear.detach and not gone else None, decky.logger.info)
        self.plumber = Plumber(self.gear.back, self.reconnect.running, decky.logger.info)
        self.pad = {}                 # the controllers' own settings, as last read
        self.applied = {}             # back button jobs as last stored in the controllers
        self.buttons_ok = True
        self.button_way = self._way("buttons")
        self.trying = self.listening = None        # the jobs of the back buttons while they are being checked

    def _settings_file(self):
        return os.path.join(self.kept, "settings.json")

    def _there(self, app):
        """Is another of our apps on? None: not installed. It can have an old name."""
        found = [self.plugins[n] for n in app.names if n in self.plugins]
        return any(found) if found else None

    def _heir_ready(self):
        """Remappy Buttons is there and has copied what it needs, see handover.py."""
        return system.says(decky.DECKY_HOME, REMAPPY.name, "took_over") is True and rename.installed(decky.DECKY_HOME).get(REMAPPY.name) is True

    def _buttons_here(self):
        """Does this app still show the buttons, the vibration and the touchpad? Until Remappy Buttons
        can be had, and after that for those who chose something here."""
        s = self.settings
        return s["moved"] is None and not self._there(REMAPPY) and (not self.heir_out or handover.chosen(s))

    def _move_out(self):
        self.settings = handover.move(self.settings)
        self._save()
        self._event("buttons_moved")

    async def _hand_over(self):
        """Remappy Buttons waits for the end of this. If it cannot be done now, then in a few seconds."""
        if self.settings["moved"] is not None or self.trying is not None or not await asyncio.to_thread(self._heir_ready):
            return
        async with self.buttons_lock, self.pad_lock:
            if self.plumber.path is not None or await asyncio.to_thread(self.plumber.look):
                if not await asyncio.to_thread(self.plumber.give, {}):
                    return
            self._move_out()
            self._controllers()
        self._configure()

    async def _movie_at_start(self):
        try:
            if not await asyncio.to_thread(self.movies.at_start, self.settings["movie"]):
                self.settings["movie"] = "steam"
                self._save()
        except OSError as e:
            decky.logger.error(f"movie: {e}")

    async def _unload(self):
        """Decky allows five seconds. Lights and buttons go back to how they were, the
        choices stay saved. The startup movie stays too: it has to survive a restart."""
        if hasattr(self, "task"):              # or it never started
            async with self.starting_over:
                await self._stop()
        await asyncio.to_thread(rename.settle, decky.DECKY_PLUGIN_DIR, decky.DECKY_HOME, NAME, OLD_NAME)

    async def _stop(self):
        self.stopping = True
        if self.task:
            self.task.cancel()
        await self.phone.close()
        self.ears.listen(None)
        await self._microphone("steam")
        done = await asyncio.to_thread(self.engine.stop)
        if self.settings["touched"] or not self.plumber.clean:
            await self._apply_buttons({})
        if self.engine.pad:
            self.engine.pad.close()
        self.sender.close()
        decky.logger.info(f"Stopped; lights given back: {done}")

    async def _uninstall(self):
        """Decky calls this for an update too. The choices stay in the settings, and
        the next start brings them back."""
        if hasattr(self, "task"):
            await self._pad_back()
            await asyncio.to_thread(self.movies.use, "steam")

    async def _start_over(self):
        """Another handheld was picked, here or in Steamy Power: everything goes back, and starts
        again for that one."""
        async with self.starting_over:
            if self.stopping or not self._other_choice():
                return
            game = self.game
            await self._pad_back()
            await self._stop()
            await self._start()
            self.game = game
            self._configure()
            await self._apply_buttons()

    def _other_choice(self):
        """Is it another handheld than at the start? Also when controllers turned up that a pick was waiting for."""
        return self.picked.get() != self.pick or \
            not self.fits and gear.for_picked(gear.of(self.device), self.s)[1]

    @parents_only(False)
    async def pick_handheld(self, id_=None):
        """By hand, for one that is not recognized. None: the app finds out by itself again."""
        if not await asyncio.to_thread(self.picked.put, id_):
            return False
        self._event("picked", handheld=id_)
        self.settings["check"] = {}
        self._save()
        if self._other_choice():
            await self._start_over()
        return True

    async def get_makers(self):
        """Every handheld there is to pick from."""
        return devices.makers()

    def _kid_mode(self):
        """Steamy Power switches Kid Mode on and off. Without it nobody could, so then
        it does not count."""
        return self._there(STEAMY) is not None

    def _locked(self):
        return self._kid_mode() and self.kid.locked()

    def _event(self, code, **kw):
        self.events.append((time.time(), code, kw))
        decky.logger.info(f"{code} {kw}")

    def _save(self):
        """Only from the main loop, so that two never get in each other's way."""
        cfg.save(self._settings_file(), self.settings)

    async def unlock(self, pin: str):
        """The PIN of Kid Mode. Opens both apps. """
        how = await asyncio.to_thread(self.kid.unlock, str(pin))
        self._event("unlock", how=how)
        return {"how": how, **self.kid.view()}

    async def lock(self):
        self.kid.lock()
        return True

    # ------------------------------------------------------------ choices
    def _appid(self):
        return str(self.game["appid"]) if self.game["appid"] else None

    def _own(self, what):
        """This game's own `what` ("lights" or "buttons"), or None if it has none."""
        g = self.settings["games"].get(self._appid())
        return g[what] if g else None

    def _in_use(self, what):
        own = self._own(what)
        return self.settings[what] if own is None else own

    def _shown_lights(self, scope):
        own = self._own("lights") if scope == "game" else None
        return self.settings["lights"] if own is None else own

    def _edit(self, what, scope):
        """The choices to change. A game gets its own copy the first time."""
        if scope != "game" or not self._appid():
            return self.settings[what]
        g = self.settings["games"].setdefault(self._appid(), {"name": self.game["name"] or "", "lights": None, "buttons": None})
        if g[what] is None:
            g[what] = copy.deepcopy(self.settings[what])
        return g[what]

    def _can(self):
        return gear.can(self.gear, self.rings.effects, self.rings.met, None if self.button_way == "stored" else self.plumber.sides())

    def _sides(self):
        """Can the two sticks differ? The original has to be asked, see side_test."""
        return self.gear.sides if self.gear.sides is not None else self.settings["sides"]

    def _configure(self):
        s, self.fitted = self.settings, self._can()
        self.engine.configure({**gear.fit(self._in_use("lights"), self.fitted), **{k: s[k] for k in cfg.EVERYWHERE},
                               "right_allowed": self._sides() is True, "cover": s["covers"].get(self._appid())})

    # ------------------------------------------------------------ watching
    async def _watch(self):
        """Controllers that come back, and other plugins."""
        usb, n = await asyncio.to_thread(self._usb), 0
        self.asleep = hw.slept()
        self.reconnect.stir(time.monotonic())
        if self.gear.detach and self.settings["moved"] is None and await asyncio.to_thread(self.reconnect.holds):
            self._held()
        await self._apply_buttons()
        await self._pad_again()
        while True:
            try:
                if hw.slept() - self.asleep > 1:       # in case Steam did not say so
                    await self.on_resume()
                now = await asyncio.to_thread(self._usb)
                if now != usb:
                    usb = now
                    self._event("controllers_changed", there=now is not None)
                    self.reconnect.stir(time.monotonic())
                    if now:
                        await self._remind_controllers()
                if self._other_choice():
                    self.changing = asyncio.get_running_loop().create_task(self._start_over())      # which ends this one
                    return
                await self._hand_over()
                await self._microphone()
                await self._cells()
                await self._look_for_controllers()
                if self._can() != self.fitted:       # the lights turned up later, and now we know what they can do
                    self._configure()
                if n % (LOOK_AGAIN if self.buttons_ok else 4) == 1:
                    await self._look_after_buttons()
                if n % 6 == 0:
                    self.plugins = await asyncio.to_thread(rename.installed, decky.DECKY_HOME)
                    self._ask_steamy()
                    self.rivals = await asyncio.to_thread(system.rivals, self.s, self.plugins)
                if n % (COUNT_AGAIN_S // WATCH_S) == LOOK_AGAIN:
                    self.counting = asyncio.get_running_loop().create_task(self._count())      # not awaited: the internet can be slow
                n += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                decky.logger.exception("watch error")
            await asyncio.sleep(WATCH_S)

    def _ask_steamy(self):
        """Does Steamy Power warn of an empty battery? Then the lights go with its window, see alarm.py."""
        self.engine.alarm.steamy = self._there(STEAMY) is True and system.says(decky.DECKY_HOME, STEAMY.name, "battery_warning") is True

    async def _count(self):
        """Tells how many handhelds of each model have this app, see counter.py. Once, ever."""
        if self.settings["counted"] or not await asyncio.to_thread(counter.count, self.device["id"]):
            return
        self.settings["counted"] = True
        self._save()

    async def _cells(self):
        """The controllers' own batteries, while somebody looks or wants to be told."""
        if self.stopping:
            return
        now, wanted = time.monotonic(), self.settings["also_cells"]
        looking = now - self.seen_at < PANEL_S
        if not (self.gear.detach and (looking or wanted)) or now - self.cells_at < (WATCH_S if looking else CELLS_S) - 1:
            return
        self.cells_at = now
        for side, pct in await asyncio.to_thread(self.cells.look, wanted):
            self._event("controller_low", side=side, pct=pct)
            await decky.emit("glowy_controller_low", side, pct)

    def _held(self):
        """InputPlumber is in charge here, so it may be started again when it loses the controllers."""
        if not self.settings["held"]:
            self.settings["held"] = True
            self._save()

    async def _look_for_controllers(self):
        """SteamOS can lose them, and then no button works. See reconnect.py."""
        news = await asyncio.to_thread(self.reconnect.look, time.monotonic(), self.settings["reconnect"] and self.settings["held"])
        if news == "holds":
            self._held()
        elif news:
            self._event("controllers_lost", now=news)
            if news == "started":
                await self._remind_controllers()
            else:
                await decky.emit("glowy_controllers_lost", news == "back")

    def _usb(self):
        return hw.find_usb(self.s, self.gear.usb) if self.gear.usb else None

    async def _microphone(self, want=None):
        """Every few seconds, and at once when another one is chosen."""
        want = want or self.settings["mic"]
        await (asyncio.to_thread(self.headset.give_back) if want == "steam" else asyncio.to_thread(self.headset.look, want))

    async def _remind_controllers(self):
        self.engine.woke()
        self.applied, self.plumber.path = {}, None
        for pause in (*AGAIN_S, LATE_S) if self.controls.forgetful else AGAIN_S:      # only what is still missing is sent again
            await asyncio.sleep(pause)
            if self.stopping:
                return
            await self._apply_buttons()
            await self._pad_again()

    async def _look_after_buttons(self):
        """InputPlumber may have been started again, and then it knows nothing of our jobs."""
        if self.gear.back and (self._in_use("buttons") or not self.plumber.offers):
            self.plumber.path = None
            await self._apply_buttons()

    async def _apply_buttons(self, wanted=None):
        """The jobs of the back buttons, through InputPlumber or, where that is not used, stored
        in the controllers. A button that never had a job is never touched."""
        if not self.gear.back:
            return
        async with self.buttons_lock:
            if wanted is None:
                wanted = self._in_use("buttons") if self.trying is None else self.trying
            there = self.plumber.path is not None or await asyncio.to_thread(self.plumber.look)
            stored = self.gear.remap and (there is False or bool(there) and self.button_way == "stored")
            if there:
                self.buttons_ok = await asyncio.to_thread(self.plumber.give, {} if stored else wanted)
                if not stored and self.settings["touched"] and await self._store_jobs({}):       # from an older version, or the check
                    self.settings["touched"] = []
                    self._save()
            if stored:
                self.buttons_ok = await self._store_jobs(wanted)
            elif not there:
                self.buttons_ok = not wanted

    async def _store_jobs(self, wanted):
        """In the controllers of a Legion Go. Sends only what changed."""
        touched, ok = set(self.settings["touched"]), True
        for b in BACK:
            job = wanted.get(b)
            if not job and b not in touched or b in self.applied and self.applied[b] == job:
                continue
            if job and b not in touched:
                touched.add(b)
                self.settings["touched"] = [x for x in BACK if x in touched]
                self._save()
            # Twice, because a sleeping controller can miss the first one.
            sent = [await asyncio.to_thread(self.sender.send, job_command(b, job)) for _ in range(2)]
            if all(sent):
                self.applied[b] = job
            else:
                ok = False
            await asyncio.sleep(0.02)
        return ok

    async def _control(self, name, value):
        """One controller setting. How it was before the first change is kept."""
        if name not in self.settings["originals"]:
            before = await asyncio.to_thread(self.controls.raw, name)
            if before:
                self.settings["originals"].setdefault(name, before)
                self._save()
        return await asyncio.to_thread(self.controls.write, name, value)

    async def _pad_again(self):
        """The controller settings chosen here, after a start or a reconnect."""
        async with self.pad_lock:
            self.controls.forget()
            now = await asyncio.to_thread(self.controls.read)
            for name, value in list(self.settings["pad"].items()):
                if name in now and (now[name] != value or name in self.controls.doubt):
                    await self._control(name, value)

    async def _pad_back(self):
        async with self.pad_lock:
            for name, value in list(self.settings["originals"].items()):
                if await asyncio.to_thread(self.controls.put_back, name, value):
                    self.settings["originals"].pop(name, None)
            self._save()

    # ------------------------------------------------------------ for the panel
    async def get_state(self, scope="all"):
        if self.waits:
            return None
        s = self.settings
        game = scope == "game" and self._appid() is not None
        own = {k: self._own(k) if game else None for k in ("lights", "buttons")}
        can, shown = self._can(), self._shown_lights(scope)
        return {
            "version": VERSION, "supported": self.supported, "model": self.info["model"],
            "device": {**self.device, "fits": self.fits}, "can": can,
            "game": self.game, "scope": "game" if game else "all",
            "lights": gear.fit(shown, can), "favorite": self._favorite(shown),
            "favorites": [{"id": f["id"], "lights": gear.fit(f["lights"], can)} for f in s["favorites"]],
            "options": {k: options.of((s if own["lights"] is None else own)["lights"]["opts"], k) for k in options.OPTIONS},
            "buttons": s["buttons"] if own["buttons"] is None else own["buttons"],
            "games": [{"appid": k, "name": g["name"], "lights": g["lights"] and gear.fit(g["lights"], can), "buttons": g["buttons"] is not None}
                      for k, g in sorted(s["games"].items(), key=lambda x: x[1]["name"].lower())],
            "own": {k: self._own(k) is not None for k in ("lights", "buttons")},
            "extras": {**{k: s[k] for k in cfg.EVERYWHERE}, "headset_mic": s["mic"] == "headset"},      # older pages read the last one
            "home": HOME, "reconnect": self.reconnect.works and s["moved"] is None, "headset": self.headset.now,
            "sides": self._sides(), "movie": s["movie"], "movie_files": self.movies.names, "movies": self.movies.built_in(), "my_movies": self.movies.own(),
            "has_cover": self._appid() in s["covers"],
            "pad": self.pad, "buttons_ok": self.buttons_ok, "rivals": self.rivals,
            "sister": self._there(STEAMY), "frame": self._frame(),
            "check": {part: done["ok"] for part, done in self._checked().items() if part in check.PARTS},
            "ways": {"lights": list(self.rings.ways), "buttons": self._button_ways()},
            "welcome": s["welcomed"] != self.model, "asked": s["welcomed"] != self.model and self.model == system.noted(decky.DECKY_HOME, STEAMY.names, "welcomed"),
            "moved": s["moved"] is not None, "heir": self._there(REMAPPY), "heir_out": self.heir_out or s["moved"] is not None, "buttons_here": self._buttons_here(),
            "kid": self.kid.view() if self._kid_mode() else {"on": False, "locked": False, "open_s": 0, "wait_s": 0, "forgot": False},
        }

    def _frame(self):
        e, now = self.engine, time.monotonic()
        opened, self.seen_at = now - self.seen_at > PANEL_S, now
        if opened and self.task:
            self.first_look = asyncio.get_running_loop().create_task(self._cells())
        return {**e.shown, "cells": self.cells.now, "problem": e.problem, "listening": e.listener.kind,
                "heard": round(e.listener.now["loud"], 2), "felt": e.rumble.felt,
                "pct": e.pct, "temp": None if e.temp is None else round(e.temp)}

    async def get_frame(self):
        return self._frame()

    def _light_ok(self, change):
        can = self._can()
        return (can["lights"] and isinstance(change, dict) and all(k in cfg.LIGHTS and cfg._ok(k, v) for k, v in change.items())
                and change.get("look", "solid") in can["looks"] and ("react" not in change or change["react"] in can["reacts"]))

    @parents_only(False)
    async def set_light(self, change: dict, scope="all"):
        if not self._light_ok(change):
            return False
        now = self._edit("lights", scope)
        now.update(cfg.merge(now, change))
        self._save()
        self._event("lights", scope=scope, **change)
        self._configure()
        return True

    @parents_only(False)
    async def keep_favorite(self, scope="all"):
        """Remembers what the lights do now, to come back to it with one press."""
        now, all_ = self._shown_lights(scope), self.settings["favorites"]
        if not cfg.essence(now) or self._favorite(now) or len(all_) >= cfg.MOST_FAVORITES:
            return False
        all_.append({"id": secrets.token_hex(4), "lights": copy.deepcopy(now)})
        self._save()
        return True

    @parents_only(False)
    async def use_favorite(self, id_: str, scope="all"):
        kept = next((f["lights"] for f in self.settings["favorites"] if f["id"] == id_), None)
        if not kept or not self._can()["lights"]:
            return False
        self._edit("lights", scope).update(copy.deepcopy(kept))
        self._save()
        self._event("favorite", scope=scope, shows=kept[kept["mode"]])
        self._configure()
        return True

    @parents_only(False)
    async def drop_favorite(self, id_: str):
        self.settings["favorites"] = [f for f in self.settings["favorites"] if f["id"] != id_]
        self._save()
        return True

    def _favorite(self, lights):
        """The id of the favorite that looks just like this, or None."""
        now = cfg.essence(lights)
        return next((f["id"] for f in self.settings["favorites"] if now and cfg.essence(f["lights"]) == now), None)

    @parents_only(False)
    async def try_light(self, change=None):
        """A color somebody is looking at but has not chosen yet."""
        if not change:
            self.engine.end_trial()
        elif self._light_ok(change) and "opts" not in change:
            self.engine.try_out(change)
        return True

    @parents_only(False)
    async def set_button(self, button: str, job=None, scope="all"):
        can = self._can()
        if not any(button in some for some in can["back"].values()) or job is not None and job not in JOBS and not (can["more_jobs"] and job in MORE):
            return False
        own = self._edit("buttons", scope)
        own.pop(button, None)
        if job:
            own[button] = job
        self._save()
        self._event("button", button=button, job=job, scope=scope)
        await self._apply_buttons()
        return self.buttons_ok

    @parents_only(False)
    async def like_every_game(self, what: str):
        g = self.settings["games"].get(self._appid())
        if g and what in ("lights", "buttons"):
            g[what] = None
            if g["lights"] is None and g["buttons"] is None:
                return await self._forget(self._appid())
            self._save()
            self._configure()
            await self._apply_buttons()
        return True

    @parents_only(False)
    async def forget_game(self, appid: str):
        return str(appid) in self.settings["games"] and await self._forget(str(appid))

    async def _forget(self, appid):
        """That game does what every other one does."""
        del self.settings["games"][appid]
        self._save()
        self._configure()
        await self._apply_buttons()
        return True

    @parents_only(False)
    async def set_extra(self, name: str, value):
        if name not in cfg.EVERYWHERE or type(value) is not type(cfg.EVERYWHERE[name]) or (
                name == "idle_min" and value not in cfg.IDLE or name == "mic" and value not in cfg.MICS):
            return False
        self.settings[name] = value
        self._save()
        self._configure()
        if name == "mic":
            self._event("microphone", choice=value)
            await self._microphone()
        return True

    @parents_only(False)
    async def test_mic(self, on: bool):
        """Listens for a moment, so somebody can see that the microphone works. The
        window has to keep asking with get_mic, or it stops."""
        self.ears_until = time.monotonic() + 3
        self.ears.listen("mic" if on else None)
        if on:
            asyncio.get_running_loop().create_task(self._end_test())
        return True

    async def _end_test(self):
        while self.ears.kind and time.monotonic() < self.ears_until:
            await asyncio.sleep(0.5)
        self.ears.listen(None)

    async def get_mic(self):
        self.ears_until = time.monotonic() + 3
        return {"loud": round(self.ears.now["loud"], 2), "on": self.ears.kind is not None,
                "heard": self.ears.heard_at is not None, "error": self.ears.error}

    @parents_only(False)
    async def side_test(self, answer=None):
        """None: show red on the left and blue on the right. Then: were they different?"""
        if self.gear.sides is not None:
            return False
        if answer is None:
            self.engine.try_out(SIDE_TEST, 90)
            return True
        self.settings["sides"] = answer is True
        self._event("side_test", different=answer is True)
        self._save()
        self.engine.redo()
        self._configure()
        return True

    async def stop_side_test(self):
        self.engine.end_trial()
        self.engine.redo()
        return True

    # ------------------------------------------------------------ the short check, see check.py
    def _checked(self):
        """What was found out on this handheld."""
        return self.settings["check"] if self.settings["check"].get("on") == self.model else {}

    def _way(self, part):
        """The one that worked, or None for the usual one."""
        return self._checked().get(part, {}).get("way")

    def _button_ways(self):
        return (["plumber"] if self.plumber.offers else []) + (["stored"] if self.gear.remap else [])

    @parents_only(False)
    async def check_lights(self, color: str, way: str):
        """The panel shows the same color, and asks again before it ends."""
        show = check.shown(color)
        if not show or not self._can()["lights"]:
            return False
        if way != self.rings.way:
            self.rings.go(way)
            self.engine.redo()
        self.engine.try_out(show, check.SHOW_S)
        return True

    @parents_only(False)
    async def check_buttons(self, way: str):
        """Every back button gets the same job for a moment. False if that cannot be done."""
        self.listening, self.button_way = None, way
        self.trying = {b: check.JOB for some in self._can()["back"].values() for b in some}
        await self._apply_buttons()
        if not self.trying or not self.buttons_ok:
            await self.check_end()
            return False
        self.listening = check.Listening(self.s)
        asyncio.get_running_loop().create_task(self._listen(self.listening))
        return True

    async def _listen(self, ears):
        while self.listening is ears and not self.stopping and await asyncio.to_thread(ears.look):
            await asyncio.sleep(check.LISTEN_S)
        ears.close()
        if self.listening is ears and not self.stopping:       # nobody asks any more
            await self.check_end()

    async def check_heard(self):
        """Did the job of a back button arrive?"""
        return bool(self.listening and self.listening.asked())

    @parents_only(False)
    async def check_shake(self):
        """False if it cannot be asked to from here. Then the panel asks Steam."""
        async with self.buttons_lock:
            return self.settings["moved"] is None and await asyncio.to_thread(self.plumber.shake)

    @parents_only(False)
    async def check_answer(self, part: str, ok: bool, way=None):
        if part not in check.PARTS or self.settings["moved"] is not None and part in handover.CHECKS:
            return False
        self.settings["check"] = {**self._checked(), "on": self.model, part: {"ok": ok is True, "way": way if ok is True and isinstance(way, str) else None}}
        self._save()
        self._event("check", part=part, ok=ok, way=way)
        await self.check_end()
        return True

    async def check_end(self):
        """Everything as it was, in the way that is known to work."""
        self.rings.go(self._way("lights"))
        self.engine.end_trial()
        self.engine.redo()
        self.listening = None
        if self.trying is not None or self.button_way != self._way("buttons"):
            self.trying, self.button_way = None, self._way("buttons")
            await self._apply_buttons()
        return True

    async def welcomed(self):
        """The welcome window was read. It comes back on another handheld only."""
        self.settings["welcomed"] = self.model
        self._save()
        return True

    async def read_pad(self):
        self.pad = await asyncio.to_thread(self.controls.read)
        for name in UNSURE:                       # shown only once it was chosen here
            if name in self.pad and name not in self.settings["pad"]:
                self.pad[name] = OTHER
        return self.pad

    @parents_only(False)
    async def set_pad(self, name: str, value: str):
        if name not in self.controls.all:
            return False
        async with self.pad_lock:
            ok = await self._control(name, value)
            if ok:
                self.settings["pad"][name] = value
                self._save()
        now = (await self.read_pad()).get(name)
        self._event("controller_setting", name=name, asked=value, now=now)
        return ok and now == value

    @parents_only("locked")
    async def set_movie(self, choice: str):
        try:
            error = await asyncio.to_thread(self.movies.use, choice)
        except OSError as e:
            decky.logger.error(f"movie: {e}")
            error = "failed"
        self._event("movie", choice="own" if choice.startswith(MINE) else choice, error=error)
        if not error:
            self.settings["movie"] = choice
            self._save()
        return error

    # A movie of one's own: it arrives (from a phone or a folder), the panel reads it
    # with movie_part("incoming"), turns it into WebM, and sends that back.
    def _from_phone(self, name):
        self.movies.incoming_name = title(name)
        return "working" if kind(self.movies.incoming) else "failed"

    @parents_only(None)
    async def open_phone(self):
        """Returns the address of the page for the phone, or None without a network."""
        return await self.phone.open(functools.partial(pages.movie, self.device["name"]))

    async def close_phone(self):
        await self.phone.close()
        await asyncio.to_thread(self.movies.clear)
        return True

    async def get_phone(self):
        return {"state": self.phone.state, "percent": self.phone.percent, "url": self.phone.url,
                "kind": kind(self.movies.incoming) if self.phone.state == "working" else None}

    @parents_only({"error": "locked", "kind": None})
    async def take_movie(self, path: str):
        """A file from a folder on the device."""
        try:
            error = await asyncio.to_thread(self.movies.take, path)
        except OSError as e:
            decky.logger.error(f"movie: {e}")
            error = "failed"
        return {"error": error, "kind": None if error else kind(self.movies.incoming)}

    async def movie_part(self, choice: str, offset: int = 0):
        return await asyncio.to_thread(self.movies.part, choice, offset)

    @parents_only(False)
    async def put_movie(self, data: str, first: bool = False):
        try:
            return await asyncio.to_thread(self.movies.put, data, first)
        except (OSError, ValueError) as e:
            decky.logger.error(f"movie: {e}")
            return False

    @parents_only("locked")
    async def finish_movie(self, ok: bool = True, as_it_is: bool = False):
        """The panel is done, or could not read the file. A good movie is used at once."""
        choice = await asyncio.to_thread(self.movies.finish, as_it_is) if ok and len(self.movies.own()) < KEEP else None
        error = await self.set_movie(choice) if choice else "full" if ok and len(self.movies.own()) >= KEEP else "failed"
        if self.phone.state != "closed":
            self.phone.state = "failed" if error else "done"
        return error

    @parents_only(False)
    async def forget_movie(self, choice: str):
        if self.settings["movie"] == choice:
            await self.set_movie("steam")
        return await asyncio.to_thread(self.movies.forget, choice)

    async def set_running_game(self, appid=None, name=None):
        self.game = {"appid": appid, "name": name}
        self._event("game", running=appid is not None)      # which one is nobody's business: this goes into the report
        self._configure()
        await self._apply_buttons()
        return appid is not None and str(appid) not in self.settings["covers"]

    async def set_cover(self, appid, two: list):
        """The two strongest colors of a game's cover, found by the panel."""
        if not str(appid).isdecimal() or not isinstance(two, list) or len(two) != 2 or not all(colors.parse(c) for c in two):
            return False
        covers = self.settings["covers"]
        covers[str(appid)] = two
        while len(covers) > cfg.KEEP_COVERS:
            del covers[next(iter(covers))]
        self._save()
        self._configure()
        return True

    @parents_only(False)
    async def put_back(self):
        """Everything the way it was before Glowy Lights."""
        s = self.settings
        s["lights"]["mode"], s["buttons"], s["games"], s["pad"] = None, {}, {}, {}
        s["mic"] = "steam"
        self._save()
        await self._microphone()
        self._configure()
        await self._apply_buttons()
        await self._pad_back()
        await self.read_pad()
        self._event("put_back")
        return await self.set_movie("steam") is None and self.buttons_ok

    # ------------------------------------------------------------ backups
    async def get_backups(self):
        return {"places": await asyncio.to_thread(self.backups.places), "list": await asyncio.to_thread(self.backups.list)}

    async def save_backup(self, place: str, name: str):
        s = {k: v for k, v in self.settings.items() if k not in cfg.THIS_DEVICE}
        got = await asyncio.to_thread(self.backups.save, place, name, s, VERSION)
        self._event("backup_saved", ok=got is not None)
        return got

    @parents_only(False)
    async def restore_backup(self, place: str, name: str):
        raw = await asyncio.to_thread(self.backups.load, place, name)
        if raw is None:
            return False
        await self._pad_back()
        new = cfg.clean(raw)
        movie = new["movie"]
        self.settings = {**new, **{k: self.settings[k] for k in cfg.THIS_DEVICE}, "movie": self.settings["movie"]}
        if self.settings["moved"] is not None:         # Remappy Buttons reads older backups itself
            self.settings = handover.move(self.settings)
        self._save()
        self._configure()
        await self._apply_buttons()
        await self._pad_again()
        await self.read_pad()
        await self.set_movie(movie)      # one's own movie may be gone; then the one in use stays
        self._event("backup_restored")
        return True

    @parents_only(False)
    async def delete_backup(self, place: str, name: str):
        return await asyncio.to_thread(self.backups.delete, place, name)

    async def connect_controllers(self):
        """For somebody whose buttons do nothing: the same by hand, on every handheld that has InputPlumber."""
        self._event("controllers_by_hand")
        if self.settings["moved"] is not None or not await asyncio.to_thread(self.reconnect.start_again):
            return False
        for _ in range(10):
            await asyncio.sleep(ASK_S)
            if await asyncio.to_thread(self.reconnect.holds):
                self.task and asyncio.get_running_loop().create_task(self._remind_controllers())
                return True
        return False

    async def on_resume(self):
        self._event("woke")
        self.asleep = hw.slept()
        self.reconnect.stir(time.monotonic())
        await self._remind_controllers()

    # ------------------------------------------------------------ updates and the sister app
    async def check_update(self, now: bool = False):
        """The panel asks this when it opens. How often GitHub itself is asked: update.due().
        With `now` at once."""
        error = None
        if update.due(self.update) or now:
            try:
                self.update["latest"] = await asyncio.to_thread(update.latest)
                self.update["failed"] = False
            except update.UpdateError as e:
                error = str(e)
                self.update["failed"] = True
            await self._look_for_heir()
        latest = self.update["latest"]
        available = update.newer(latest, VERSION)
        news = await asyncio.to_thread(update.changes, VERSION, latest) if now and available else []
        return {"latest": latest, "available": available, "error": error, "changes": news}

    async def _look_for_heir(self):
        """Can Remappy Buttons be had already, and is there something for it to do on this handheld?"""
        if not self.for_heir or self.heir_out:
            return
        try:
            self.heir_out = update.parse(await asyncio.to_thread(update.latest, update.fetcher(REMAPPY))) >= (1, 0, 0)
        except update.UpdateError:
            pass                      # not yet, or no internet: asked again with the next look for updates

    @parents_only({"error": "locked"})
    async def download_app(self, app: str | None = None):
        """This one, or another of ours. Downloads and checks, Decky does the installing."""
        try:
            if app:
                return await asyncio.to_thread(update.download, self.runtime, None, app=update.APPS[app])
            return await asyncio.to_thread(update.download, self.runtime, VERSION, decky.DECKY_PLUGIN_NAME)
        except update.UpdateError as e:
            self._event("download_failed", app=app, why=str(e))
            return {"error": str(e)}

    async def save_report(self):
        """Older pages ask only for the file."""
        return (await self._report())[0]

    async def share_report(self):
        """The file on the desktop, and an address where a phone can read it."""
        path, text = await self._report()
        return {"path": path, "url": await self.phone.open(functools.partial(pages.report, self.device["name"], text), takes=False) if path else None}

    async def _report(self):
        s = self.settings
        data = {"device": {**self.info, "app": VERSION, "taken for": self.device["name"] or "unknown", "code": self.device["code"],
                           **({"picked by hand": True, "found by itself": self.device["found"], "controllers found": self.fits} if self.device["by_hand"] else {})},
                "what it offers": self._can(),
                "now": {**self._frame(), "sides_differ": s["sides"], "buttons_ok": self.buttons_ok, "buttons_moved": s["moved"] is not None,
                        "temperature": self.engine.temp, "battery": self.engine.pct, "plugged_in": self.engine.plugged},
                "the check": {k: v if k == "on" else f"{'works' if v['ok'] else 'does not work'}, {v['way']}" for k, v in self._checked().items()},
                "choices": self._in_use("lights"), "back buttons": self._in_use("buttons"),
                "always": {k: s[k] for k in cfg.EVERYWHERE}, "controller settings": await self.read_pad(),
                "startup movie": {"choice": "own" if s["movie"].startswith(MINE) else s["movie"], "own movies": len(self.movies.own())},
                "microphone level": self.engine.listener.levels or self.ears.levels or {},
                "InputPlumber": {**await asyncio.to_thread(self.reconnect.describe), **await asyncio.to_thread(self.plumber.describe)},
                "microphones": await asyncio.to_thread(self.headset.describe), "other plugins": self.rivals}
        text = await asyncio.to_thread(report.write, self.s, data, list(self.events), self.gear.usb)
        folder = os.path.join(HOME, "Desktop")
        folder = folder if os.path.isdir(folder) else HOME
        path = os.path.join(folder, time.strftime("glowy-lights-report-%Y%m%d-%H%M%S.txt"))
        try:
            with open(path, "w") as f:
                f.write(text)
            who = os.stat(HOME)
            os.chown(path, who.st_uid, who.st_gid)
        except OSError as e:
            decky.logger.error(f"report: {e}")
            path = None
        return path, text
