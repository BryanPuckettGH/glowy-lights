"""Updates and the other two apps, without a network. The last test guards the zips that are really shipped."""

import io
import json
import pathlib
import zipfile

import pytest

from glowy import update

ROOT = pathlib.Path(__file__).parent.parent
NEW, OLD = update.OURS.names
ZIPS = {name: (ROOT / "download" / file).read_bytes() for name, file in update.OURS.zips}
ZIP = ZIPS[NEW]
VERSION = json.loads((ROOT / "package.json").read_text())["version"]


def server(version=VERSION, data=ZIP):
    return lambda path: json.dumps({"version": version}).encode() if path == "package.json" else data


def github(monkeypatch, repo):
    """Everything of ours, but only at this address. Gives what was asked for."""
    asked = []

    def get(where, path):
        asked.append((where, path))
        if where != repo or path not in ("package.json", "changes.json", "download/GlowyLights.zip", "download/GlowyLegion.zip"):
            raise update.UpdateError("not_found")
        return (ROOT / path).read_bytes()
    monkeypatch.setattr(update, "_get", get)
    return asked


def rebuilt(change):
    """The real zip with `change(name, bytes)` applied; None drops a file."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(ZIP)) as old, zipfile.ZipFile(out, "w") as new:
        for n in old.namelist():
            r = change(n, old.read(n))
            if r is not None:
                new.writestr(*r)
    return out.getvalue()


def other(name, data):
    return name.replace(NEW, "Remappy Buttons").replace("/glowy/", "/remappy/"), data.replace(NEW.encode(), b"Remappy Buttons") if name.endswith("plugin.json") else data


def test_versions():
    assert update.newer("1.10.0", "1.9.9") and not update.newer("1.3.0", "1.3.0")
    assert not update.newer("1.4.0-beta", "1.3.0") and not update.newer(None, "1.3.0") and not update.newer("2.0.0", "?")


@pytest.mark.parametrize("repo", ["glowy-lights", "glowy-legion"])
@pytest.mark.parametrize("name", [NEW, OLD])
def test_an_update_has_the_name_that_decky_knows(tmp_path, monkeypatch, repo, name):
    """Under the new address and under the old one."""
    github(monkeypatch, repo)
    r = update.download(str(tmp_path), "0.9.0", name)
    assert r["version"] == VERSION and r["name"] == name and pathlib.Path(r["path"]).read_bytes() == ZIPS[name]
    assert update.latest() == VERSION and update.changes("1.0.0", "1.1.0")


def test_without_a_connection_the_old_address_is_not_tried(monkeypatch):
    asked = []

    def get(repo, path):
        asked.append(repo)
        raise update.UpdateError("offline")
    monkeypatch.setattr(update, "_get", get)
    with pytest.raises(update.UpdateError, match="offline"):
        update.latest()
    assert asked == ["glowy-lights"]


def test_what_changed_is_only_what_is_new():
    text = (ROOT / "changes.json").read_bytes()
    entries = json.loads(text)
    assert entries[0]["version"] == VERSION and all(v["changes"] for v in entries)      # no version without its list
    got = update.changes("1.0.0", "1.1.0", lambda path: text)
    assert [v["version"] for v in got] == ["1.1.0"]
    for bad in (b"<html>", b"[1]", b"{}"):
        assert update.changes("1.0.0", "1.1.0", lambda path: bad) == []

    def gone(path):
        raise update.UpdateError("not_found")
    assert update.changes("1.0.0", "1.1.0", gone) == []


def test_another_app(tmp_path):
    good, app = rebuilt(other), update.APPS["remappy"]
    r = update.download(str(tmp_path), None, fetch=server(data=good), app=app)
    assert r["name"] == "Remappy Buttons" and open(r["path"], "rb").read() == good
    with pytest.raises(update.UpdateError, match="bad_file"):
        update.download(str(tmp_path), None, fetch=server(), app=app)        # that is us, not the other one


@pytest.mark.parametrize("code,current,fetch", [
    ("up_to_date", VERSION, server()),
    ("too_soon", "0.9.0", server(version="99.0.0")),
    ("bad_file", "0.9.0", server(data=ZIP[:5000])),
    ("bad_file", "0.9.0", server(data=b"<html>")),
    ("bad_file", "0.9.0", server(version="latest")),
    ("bad_file", "0.9.0", server(data=rebuilt(lambda n, b: None if n.endswith("index.js") else (n, b)))),
    ("bad_file", "0.9.0", server(data=rebuilt(lambda n, b: (n.replace("main.py", "../main.py"), b)))),
])
def test_bad_updates_never_reach_decky(tmp_path, code, current, fetch):
    with pytest.raises(update.UpdateError, match=code):
        update.download(str(tmp_path), current, fetch=fetch)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", ZIPS)
def test_the_shipped_zips_match_the_source(name):
    """Fails when somebody forgets `pnpm run package`."""
    update.check_zip(ZIPS[name], VERSION, name, "glowy")
    with zipfile.ZipFile(io.BytesIO(ZIPS[name])) as z:
        files = [f for pattern in ("py_modules/glowy/*.py", "movies/*.webm") for f in ROOT.glob(pattern)]
        assert len(files) > 10
        for f in (*(ROOT / n for n in ("main.py", "package.json")), *files):
            assert z.read(f"{name}/{f.relative_to(ROOT)}") == f.read_bytes(), f
        assert z.read(f"{name}/plugin.json").replace(name.encode(), NEW.encode()) == (ROOT / "plugin.json").read_bytes()


def test_when_github_is_asked_again(monkeypatch):
    """Every ten minutes, also when it slept in between, and at once after a try without internet."""
    now = [1000.0]
    clocks = []
    monkeypatch.setattr(update.time, "clock_gettime", lambda clock: clocks.append(clock) or now[0])
    seen = {"latest": None, "at": None}
    assert update.due(seen)
    now[0] += update.EVERY_S - 1
    assert not update.due(seen)
    now[0] += 1
    assert update.due(seen) and not update.due(seen)
    seen["failed"] = True
    now[0] += update.RETRY_S
    assert update.due(seen)
    assert set(clocks) == {update.time.CLOCK_BOOTTIME}      # the one that goes on during sleep
