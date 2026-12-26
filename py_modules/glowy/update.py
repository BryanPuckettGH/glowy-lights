"""Updates from GitHub, and installing the other two apps the same way: whatever version
is on the main branch is the latest one.

Decky's installer deletes the old version before it checks the new one. So the zip
is downloaded and checked here first, and Decky only ever gets a file that is good.

Used unchanged by Steamy Power, Glowy Lights and Remappy Buttons: `OURS` is the app whose
package this file lies in.
"""

import hashlib
import io
import json
import os
import ssl
import time
import urllib.request
import zipfile
from dataclasses import dataclass


@dataclass(frozen=True)
class App:
    """`repos` and `zips`: the newest first. Installed copies with the old name need a zip
    that still has it, and an address that nobody has renamed yet has to work too."""
    key: str           # also the name of its Python package
    repos: tuple
    zips: tuple        # (name in Decky, file)

    @property
    def name(self):
        return self.zips[0][0]

    @property
    def old(self):
        return self.zips[1][0] if len(self.zips) > 1 else None

    @property
    def names(self):
        return tuple(name for name, _ in self.zips)


APPS = {a.key: a for a in (
    App("steamy", ("steamy-power", "steamy-legion"), (("Steamy Power", "SteamyPower.zip"), ("Steamy Legion", "SteamyLegion.zip"))),
    App("glowy", ("glowy-lights", "glowy-legion"), (("Glowy Lights", "GlowyLights.zip"), ("Glowy Legion", "GlowyLegion.zip"))),
    App("remappy", ("remappy-buttons",), (("Remappy Buttons", "RemappyButtons.zip"),)),
)}
OURS = APPS[__package__]
OTHERS = tuple(a for a in APPS.values() if a is not OURS)
MAX_BYTES = 20_000_000
# Decky's own Python may not know where the system keeps its certificates.
CERTIFICATES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem")
EVERY_S = 10 * 60      # GitHub itself needs up to 5 minutes to show a new version
RETRY_S = 5            # right after sleep there is often no Wi-Fi yet
NEEDED = ("main.py", "plugin.json", "package.json", "dist/index.js")


class UpdateError(Exception):
    """Its text is a code the panel turns into a sentence."""


def parse(version):
    """(1, 3, 0), or None for anything that is not a plain release number."""
    parts = str(version).split(".")
    return tuple(int(p) for p in parts) if len(parts) == 3 and all(p.isdecimal() for p in parts) else None


def newer(version, than):
    a, b = parse(version), parse(than)
    return bool(a and b and a > b)


def due(seen):
    """Is it time to ask GitHub again, when the app is opened? `seen` keeps `at`, when it was
    asked last, and `failed`. The clock has to go on during sleep: with one that stands still,
    a handheld that mostly sleeps would not hear of a new version for days."""
    now, at = time.clock_gettime(time.CLOCK_BOOTTIME), seen["at"]
    if at is not None and 0 <= now - at < (RETRY_S if seen.get("failed") else EVERY_S):
        return False
    seen["at"] = now
    return True


def _get(repo, path):
    url = f"https://raw.githubusercontent.com/BryanPuckettGH/{repo}/main/{path}"
    ca = next((c for c in CERTIFICATES if os.path.exists(c)), None)
    try:
        with urllib.request.urlopen(url, timeout=20, context=ssl.create_default_context(cafile=ca)) as r:
            data = r.read(MAX_BYTES + 1)
    except OSError as e:   # every urllib error is one
        raise UpdateError("not_found" if getattr(e, "code", None) == 404 else "offline") from e
    if len(data) > MAX_BYTES:
        raise UpdateError("bad_file")
    return data


def _first(tries):
    """The first one that is there."""
    for i, attempt in enumerate(tries, 1):
        try:
            return attempt()
        except UpdateError as e:
            if str(e) != "not_found" or i == len(tries):
                raise


def fetcher(app):
    return lambda path: _first([lambda repo=repo: _get(repo, path) for repo in app.repos])


get = fetcher(OURS)


def latest(fetch=get):
    try:
        version = json.loads(fetch("package.json"))["version"]
    except (ValueError, KeyError, TypeError) as e:
        raise UpdateError("bad_file") from e
    if not parse(version):
        raise UpdateError("bad_file")
    return version


def changes(current, version, fetch=get):
    """What changed after `current`, up to `version`, newest first. The installed copy cannot
    know this, so it comes from GitHub. An update never fails over it: [] if it is not there."""
    try:
        found = [
            {"version": v["version"], "changes": [str(c)[:400] for c in v["changes"]][:40]}
            for v in json.loads(fetch("changes.json"))
            if newer(v["version"], current) and not newer(v["version"], version)
        ]
    except (UpdateError, ValueError, KeyError, TypeError):
        return []
    return sorted(found, key=lambda v: parse(v["version"]), reverse=True)


def check_zip(data, version, name, key):
    """Raises unless this is a complete, undamaged copy of the app in that version."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = z.namelist()
            if any(not n.startswith(name + "/") or ".." in n.split("/") for n in files):
                raise UpdateError("bad_file")
            if any(f"{name}/{n}" not in files for n in (*NEEDED, f"py_modules/{key}/update.py")) or z.testzip():
                raise UpdateError("bad_file")
            says = json.loads(z.read(f"{name}/plugin.json"))["name"]
            found = json.loads(z.read(f"{name}/package.json"))["version"]
    except (zipfile.BadZipFile, ValueError, KeyError, TypeError) as e:
        raise UpdateError("bad_file") from e
    if says != name:
        raise UpdateError("bad_file")
    if found != version:   # GitHub can serve an old copy for a few minutes
        raise UpdateError("too_soon")


def download(folder, current, name=None, fetch=None, app=OURS):
    """Fetches the newest version. Returns what Decky's installer needs.

    For an update, `current` is the version and `name` the name that Decky knows this copy
    by: under another one it would become a second app. Both are None for an app that is
    not installed yet. That gets the newest name it has been published under."""
    fetch = fetch or fetcher(app)
    version = latest(fetch)
    if current is not None and not newer(version, current):
        raise UpdateError("up_to_date")
    zips = [z for z in app.zips if z[0] == name] or app.zips
    name, data = _first([lambda z=z: (z[0], fetch(f"download/{z[1]}")) for z in zips])
    check_zip(data, version, name, app.key)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{app.key}.zip")
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return {"name": name, "path": path, "version": version, "hash": hashlib.sha256(data).hexdigest()}
