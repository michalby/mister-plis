"""The sync between a computer and the lab's server (mister_plis/sync): pairing, a job each way,
a broken upload resumed, the computer's limits."""

import io
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

CSV = "sample,value\nwt,0.247\nwt,0.251\nmut,0.30\n"


@pytest.fixture
def server(client):
    """The lab's server (the tests' app), with devices and accounts removed afterwards."""
    from mister_plis import app as app_module

    yield app_module
    app_module.sync_svc.devices.file.unlink(missing_ok=True)


@pytest.fixture
def computer(tmp_path, server):
    """A computer: its own jobs and uploads in a folder of its own, and its sync engine talking to the server."""
    from mister_plis.jobs import JobManager, UploadStore
    from mister_plis.runners import LocalRunner
    from mister_plis.sync.client import SyncClient

    jobs = JobManager(tmp_path / "computer" / "storage", UploadStore(tmp_path / "computer" / "uploads"), runner=LocalRunner(2))
    jobs.load_history()

    def connect(address, token):
        if address != "http://testserver":  # nothing else answers
            import httpx

            return httpx.Client(base_url=address, transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(
                httpx.ConnectError("unreachable", request=req))))
        c = TestClient(server.app, base_url=address)
        if token:
            c.headers["Authorization"] = f"Bearer {token}"
        return c

    sc = SyncClient(tmp_path / "computer" / "data", tmp_path / "computer" / "secrets", jobs, connect=connect)
    sc.uploads = jobs.uploads
    return sc


def run_on(jobs, name="Ola", keyword="computer"):
    """Run the test tool toy-table on a job manager (a computer's), as ``name``."""
    from mister_plis.registry import registry

    tool = registry.get("toy-table")
    up = jobs.uploads.save("run1.csv", io.BytesIO(CSV.encode()))
    rows = tool.suggesters["samples"]([up], {})
    job = jobs.submit(tool, {"files": [up.id], "samples": rows}, prefs={"name": name, "lang": "en"}, keyword=keyword)
    jobs.wait(job, 30)
    assert job.status == "done", job.error
    return job


def test_hello_says_how_the_server_syncs(client):
    from mister_plis.sync import SYNC_API

    h = client.get("/api/sync/v1/hello").json()
    assert h["sync_api"] == SYNC_API and "instance_id" in h and isinstance(h["seq"], int)


def test_every_sync_route_but_hello_and_pair_needs_a_device(client):
    from fastapi.routing import APIRoute

    from mister_plis.app import app

    checked = 0
    for r in app.routes:
        if not isinstance(r, APIRoute) or not r.path.startswith("/api/sync/v1/") or r.path.endswith(("/hello", "/pair")):
            continue
        for method in r.methods - {"HEAD", "OPTIONS"}:
            path = r.path.replace("{job_id}", "20260101-000000-abcdef").replace("{uid}", "0" * 24).replace("{rel:path}", "out/x")
            for headers in ({}, {"Authorization": "Bearer mpd_not-a-token"}):
                res = client.request(method, path, headers=headers)
                assert res.status_code == 401, (method, r.path, res.status_code)
            checked += 1
    assert checked >= 8


def test_pairing_without_accounts_needs_only_a_name(computer, server):
    st = computer.pair("testserver", "Ola", "", "Ola's MacBook", "macOS")
    assert st["paired"] and st["person"] == "Ola" and st["device"] == "Ola's MacBook"
    assert computer.jobs.device_short == "ola-s-macbook"
    devices = server.sync_svc.devices.list()
    assert [d["name"] for d in devices] == ["Ola's MacBook"]
    assert "mpd_" not in server.sync_svc.devices.file.read_text()  # only the token's hash is kept
    assert (computer.token_file.stat().st_mode & 0o077) == 0


def test_pairing_with_accounts_needs_the_password(computer, accounts_on, server):
    with pytest.raises(Exception, match="Wrong name or password"):
        computer.pair("http://testserver", "Mo Member", "wrong-password", "Mo's computer")
    st = computer.pair("http://testserver", "Mo Member", "member-password", "Mo's computer")
    assert st["person"] == "Mo Member"
    # removing the account ends the device's sync at once
    admin = accounts_on("Ada Admin")
    assert admin.request("DELETE", "/api/accounts", json={"name": "Mo Member"}).status_code == 200
    r = computer.sync_once()
    assert not r["ok"] and "isn't paired" in r["error"]


def test_a_computer_job_reaches_the_server_whole(computer, server):
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    job = run_on(computer.jobs)
    assert job.id.endswith("-ola-s-macbook") and job.device == "Ola's MacBook"
    assert [j.id for j in computer.pending()] == [job.id]
    r = computer.sync_once()
    assert r["ok"] and r["sent"] == 1, r
    there = server.jobs.get(job.id)
    assert there is not None and there.user == "Ola" and there.device == "Ola's MacBook" and there.backed_up is None
    there.load()
    assert there.outputs and all((there.workdir / f["path"]).is_file()
                                 for f in __import__("mister_plis.sync.manifest", fromlist=["x"]).build(job.workdir, job.id)["files"])
    assert computer.pending() == [] and computer.sync_once()["sent"] == 0  # sent once
    # renamed on the server: the computer's own job takes the new title
    assert TestClient(server.app).post(f"/api/jobs/{job.id}/title", json={"title": "Batch B"}).status_code == 200
    computer.sync_once()
    assert computer.jobs.get(job.id).title == "Batch B"
    # the server's journal tells the computer about it, and the computer doesn't fetch its own job back
    assert computer.sync_once()["received"] == 0
    # its result files open on the server as they did on the computer
    urls = sorted(set(re.findall(r"/api/jobs/[^\"']+/files/[^\"']+", json.dumps(there.outputs))))
    assert urls
    for url in urls:
        assert TestClient(server.app).get(url).status_code == 200, url


def test_a_job_run_on_the_server_comes_to_its_persons_computer(computer, server, client):
    from test_backup import _run

    computer.pair("http://testserver", "Zofia Synch", "", "Zofia's PC")
    computer.sync_once()
    job = _run(client, computer.dir.parent, keyword="server", name="Zofia Synch")
    other = _run(client, computer.dir.parent, keyword="other", name="Somebody Else")
    r = computer.sync_once()
    assert r["ok"] and r["received"] >= 1, r
    here = computer.jobs.get(job["id"])
    assert here is not None and here.user == "Zofia Synch"
    here.load()
    assert here.outputs and computer.jobs.get(other["id"]) is None  # only the person's own jobs
    for o in here.outputs:
        for key in ("url", "src"):
            if isinstance(o.get(key), str) and o[key].startswith("/api/jobs/"):
                rel = o[key].split("/files/", 1)[1]
                assert (here.workdir / rel).is_file(), rel
    # renamed on the server: only the record changes on the computer
    assert client.post(f"/api/jobs/{job['id']}/title", json={"title": "Day 3"}).status_code == 200
    computer.sync_once()
    assert computer.jobs.get(job["id"]).title == "Day 3"
    # …and renamed on the computer: the server's copy follows at the next sync
    computer.jobs.set_title(computer.jobs.get(job["id"]), "Day 4")
    computer.rename(job["id"], "Day 4")
    assert computer.sync_once()["ok"] and server.jobs.get(job["id"]).title == "Day 4"
    assert computer.state()["titles"] == {} and computer.jobs.get(job["id"]).title == "Day 4"
    computer.rename(other["id"], "not mine")  # another person's job: refused by the server, and let go
    computer.sync_once()
    assert server.jobs.get(other["id"]).title != "not mine" and computer.state()["titles"] == {}
    # the lab's list, without files, while the server is reachable
    assert {j["id"] for j in computer.lab_jobs("lab")} >= {job["id"], other["id"]}


def test_a_broken_upload_carries_on_where_it_stopped(computer, server, tmp_path):
    from mister_plis.sync import manifest

    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    big = tmp_path / "big.bin"
    big.write_bytes(bytes(range(256)) * 40_000)  # 10 MB: two pieces
    sha = manifest.sha256(big)
    c = computer.connect("http://testserver", computer._token())
    info = computer._call(c, "POST", "/uploads", json={"name": "big.bin", "size": big.stat().st_size, "sha256": sha})
    first = big.read_bytes()[:3_000_000]
    assert computer._call(c, "PUT", f"/uploads/{info['id']}", params={"offset": 0}, content=first)["offset"] == 3_000_000
    st = computer.state()
    st["uploads"]["job/out/big.bin"] = {"id": info["id"], "sha256": sha}
    computer.save(st)
    uid = computer.upload_file(c, "job/out/big.bin", big, big.stat().st_size, sha)  # resumes at 3 000 000
    assert uid == info["id"]
    assert computer._call(c, "GET", f"/uploads/{uid}")["done"]
    # a piece at the wrong place is refused with where the server is
    r = c.put(f"/api/sync/v1/uploads/{uid}", params={"offset": 5}, content=b"x")
    assert r.status_code in (200, 409)


def test_a_commit_is_checked_before_it_is_used(computer, server):
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    c = computer.connect("http://testserver", computer._token())
    rec = {"id": "20260101-000000-aaaaaa-ola-s-macbook", "tool_id": "toy-table", "status": "done", "created": time.time()}
    for path in ("../evil.txt", "job.json", "/etc/passwd", "out/../../x"):
        r = c.post(f"/api/sync/v1/jobs/{rec['id']}/commit", json={"record": rec, "files": [{"path": path, "upload": "0" * 24}]})
        assert r.status_code == 422, path
    r = c.post(f"/api/sync/v1/jobs/{rec['id']}/commit", json={"record": {**rec, "status": "running"}, "files": []})
    assert r.status_code == 422
    assert server.jobs.get(rec["id"]) is None


def test_the_computer_keeps_its_newest_jobs_and_everything_unsent(computer, server):
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    computer.update(keep_jobs=2)
    made = [run_on(computer.jobs, keyword=f"k{i}") for i in range(4)]
    for j, t in zip(made, (1000, 2000, 3000, 4000)):
        j.created = t  # oldest first
    assert computer.retention() == 0  # none sent yet: all kept
    assert computer.sync_once()["sent"] == 4
    assert {j.id for j in computer.jobs.recent(10)} == {made[2].id, made[3].id}
    assert all(server.jobs.get(j.id) for j in made)  # the server has every one
    assert computer.bring(made[0].id)  # and gives an older one back on request
    assert computer.jobs.get(made[0].id) is not None


def test_a_removed_device_can_no_longer_sync(computer, server, client):
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    dev = server.sync_svc.devices.list()[0]
    assert client.get("/api/devices").json()["devices"][0]["id"] == dev["id"]
    assert client.delete(f"/api/devices/{dev['id']}").status_code == 200
    r = computer.sync_once()
    assert not r["ok"] and "isn't paired" in r["error"]


def test_the_journal_starts_over_when_asked_for_what_it_forgot(tmp_path):
    from mister_plis.sync.journal import Journal

    j = Journal(tmp_path)
    for i in range(5):
        j.add("job", f"j{i % 2}")
    out = j.since(0)
    assert [e["id"] for e in out["entries"]] == ["j1", "j0"] and out["seq"] == 5  # the newest of each, in order
    j.floor = 3
    assert j.since(1)["reset"]
    assert j.since(9)["reset"]  # a client ahead of it: the journal went back (a snapshot brought back): start over
    again = Journal(tmp_path)
    assert again.seq == 5 and json.loads(again.file.read_text().splitlines()[0])["seq"] == 1


def test_the_computers_own_routes(computer, server, client, client_app):
    """/api/client/* on a computer (role = "client"): its status, connecting, syncing, what it keeps; none on a server."""
    assert client.get("/api/client/status").json() == {"role": "server"}
    assert client.post("/api/client/sync", json={}).status_code == 404
    client = client_app(computer)
    assert client.get("/api/client/status").json()["paired"] is False
    r = client.post("/api/client/pair", json={"address": "nowhere:1", "name": "Ola", "device": "Ola's MacBook"})
    assert r.status_code == 422 and "can't be reached" in r.json()["error"]
    r = client.post("/api/client/pair", json={"address": "testserver", "name": "Ola", "device": "Ola's MacBook"})
    assert r.status_code == 200 and r.json()["paired"], r.text
    run_on(computer.jobs)
    r = client.post("/api/client/sync", json={}).json()
    assert r["ok"] and r["sent"] == 1 and r["status"]["to_send"] == 0
    assert client.post("/api/client/settings", json={"keep_jobs": 3}).status_code == 422
    assert client.post("/api/client/settings", json={"keep_jobs": 50, "keep_gb": 5}).json()["keep_jobs"] == 50
    assert client.post("/api/client/pin", json={"id": "x", "pinned": True}).json() == {"pinned": True}
    assert client.get("/sync").status_code == 200
    st = client.get("/api/client/status").json()
    assert st["conflicts"] == 0 and st["queued"] == 0 and not st["offline"] and not st["held"]
    assert st["plain_http"]  # http to another computer: the page says it isn't encrypted
    assert client.post("/api/client/unpair", json={}).json()["paired"] is False


def test_the_computer_gets_the_servers_tools(computer, server):
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    changed = []
    computer.on_tools = lambda: changed.append(1)
    assert computer.sync_once()["ok"]
    names = {p.name for p in computer.tool_folders()}
    assert names == {f["name"] for f in server.registry.folders} and changed
    assert computer.state()["tool_order"] == [f["name"] for f in server.registry.folders]  # the server's order
    some = computer.tool_folders()[0]
    assert (some / "mister-plis-tools.toml").is_file() or any(some.glob("*.py"))
    changed.clear()
    computer.sync_once()
    assert not changed  # the same versions: nothing fetched again


def test_an_archive_leaves_out_local_environments_and_a_cut_switch_keeps_the_old_copy(tmp_path):
    from mister_plis.sync.client import plain_http
    from mister_plis.sync.server import tar_file, untar_into

    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "tool.py").write_text("x = 1")
    for junk in (".venv/lib/big.so", ".pytest_cache/v", "pkg/__pycache__/tool.pyc"):
        (src / junk).parent.mkdir(parents=True, exist_ok=True)
        (src / junk).write_text("junk")
    (src / "link").symlink_to(tmp_path)
    archive = tar_file(src)
    dest = tmp_path / "copy"
    untar_into(archive, dest)
    archive.unlink()
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == ["pkg/tool.py"]
    # a switch cut short (the old copy moved aside, the new one not yet in): the old copy is put back, never removed
    dest.rename(tmp_path / "copy.sync-old")
    import tarfile

    try:
        untar_into(b"not a tar", dest)
    except tarfile.TarError:
        pass
    assert (dest / "pkg" / "tool.py").is_file()
    assert [plain_http(a) for a in ("http://192.168.1.20:8000", "https://lab.example", "http://127.0.0.1:8000",
                                    "http://lab.tail1234.ts.net", "http://100.101.102.103")] == [True, False, False, False, False]


def test_a_tool_the_lab_runs_on_the_server_waits_on_the_computer_then_comes_back(computer, server, client):
    from mister_plis.jobs import WAITING
    from mister_plis.registry import registry

    assert client.post("/api/tools/where", json={"on_server": ["toy-table"]}).status_code == 200
    try:
        computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
        computer.sync_once()  # learns where each tool runs
        tool = registry.get("toy-table")
        assert computer.runs_on_server(tool) and not computer.runs_on_server(registry.get("toy-calc"))
        up = computer.jobs.uploads.save("run1.csv", io.BytesIO(CSV.encode()))
        rows = tool.suggesters["samples"]([up], {})
        job = computer.jobs.submit(tool, {"files": [up.id], "samples": rows}, prefs={"name": "Ola"}, keyword="render", start=False)
        assert job.status == WAITING and job.inputs["files"][0]["kept"]
        assert computer.status()["waiting"] == 1
        r = computer.sync_once()  # sends it; the server runs it
        assert r["ok"], r
        there = server.jobs.get(job.id)
        assert there is not None and there.device == "Ola's MacBook"
        server.jobs.wait(there, 30)
        assert there.status == "done", there.error
        computer.sync_once()  # brings the results back
        here = computer.jobs.get(job.id)
        assert here.status == "done" and here.workdir.is_dir()
        here.load()
        assert here.outputs and computer.status()["waiting"] == 0
        assert computer.pending() == []  # the server has it already: nothing to send back
    finally:
        client.post("/api/tools/where", json={"on_server": []})


def test_where_tools_run_is_a_lab_setting(client):
    from mister_plis.app import lab, toolsources

    try:
        assert client.post("/api/tools/where", json={"on_server": ["bad id!"]}).status_code == 422
        assert client.post("/api/tools/where", json={"on_server": ["toy-table"]}).json()["on_server"] == ["toy-table"]
        assert lab.current()["tools"]["on_server"] == ["toy-table"]
        assert any(t["id"] == "toy-table" and t["on_server"] for t in client.get("/api/tools/where").json()["tools"])
        toolsources._save()  # e.g. a tool source added later: the choice stays
        assert toolsources.on_server() == ["toy-table"]
    finally:
        toolsources.set_on_server([])


def test_what_the_computers_sync_imports_is_installed_everywhere():
    """httpx is a development package too (FastAPI's TestClient): a computer needs it as one of the app's own."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert "\nhttpx" in (root / "requirements.txt").read_text() and "\nhttpx==" in (root / "requirements.lock").read_text()


def test_a_source_whose_packages_mister_plis_already_has_installs_nothing(computer):
    """pip makes no folder when every package is there already (the basic tools need only scipy): no error either."""
    src = computer.tools_dir / "basic"
    src.mkdir(parents=True)
    (src / "requirements.txt").write_text("numpy\n", encoding="utf-8")
    computer.install_packages("basic")
    assert (computer.packages_dir / "basic").is_dir() and not (computer.packages_dir / "basic.partial").exists()


def test_the_labs_own_tool_stands_in_for_the_bundled_one_on_a_computer_too(computer, tmp_path):
    """As on the server: a lab's tool source (its folder named as on the server, its manifest another name) and the
    basic tools with a tool of the same id — the lab's is loaded, the bundled one left out, and nothing is broken."""
    import shutil

    from mister_plis.registry import Registry
    from mister_plis.toolsources import ToolSources

    fixture = __import__("pathlib").Path(__file__).parent / "fixtures" / "toolsource"
    for folder, name in (("basic", "basic"), ("png_tools", "lab")):
        dest = computer.tools_dir / folder
        shutil.copytree(fixture, dest)
        man = dest / "mister-plis-tools.toml"
        man.write_text(man.read_text(encoding="utf-8").replace('name = "fixture"', f'name = "{name}"'), encoding="utf-8")
    computer.update(tool_order=["png_tools", "basic"], tool_bundled=["basic"])  # as the server's /tools says
    folders = computer.tool_folders()
    assert [p.name for p in folders] == ["png_tools", "basic"]

    ts = ToolSources(tmp_path / "data", local_paths=folders)  # as app.py's _client_tools does
    ts.local_packages = {"png_tools": tmp_path / "pkgs"}
    ts.local_bundled = {p for p in folders if p.name in computer.bundled_tools()}
    loaded = ts.folders()
    assert loaded[0]["name"] == "lab" and loaded[0]["packages"] == tmp_path / "pkgs" and not loaded[0].get("bundled")
    assert loaded[1]["bundled"]
    reg = Registry()
    reg.load(loaded)
    assert not reg.broken and reg.tools and {t.source for t in reg.tools.values()} == {"lab"}


def test_a_computer_follows_its_servers_version_and_settings(client, computer, server, monkeypatch, client_app):
    """The client app installs the commit the lab's server runs (/api/client/status: server_commit), and Settings on a
    computer holds only its own settings: the lab's are changed on the server, and reach the computer at each sync."""
    from mister_plis import __version__, updater

    monkeypatch.setitem(updater.RUNNING, "commit", "a" * 40)
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    st = computer.status()
    assert st["server_version"] == __version__ and st["server_commit"] == "a" * 40
    monkeypatch.setitem(updater.RUNNING, "commit", "b" * 40)  # the server was updated
    assert computer.sync_once()["ok"] and computer.status()["server_commit"] == "b" * 40

    # the lab's profile comes with the server's hello: its name (sidebar, PDFs), language, the modules it has on
    monkeypatch.setattr(server.backups, "lab_name", lambda: "Smith Lab")
    assert computer.sync_once()["ok"]
    lab = computer.lab_profile()
    assert lab["lab_name"] == "Smith Lab" and sorted(lab["modules_on"]) == sorted(server.modules.loaded)

    here = client_app(computer)
    page = here.get("/settings").text
    assert 'id="tab-you"' in page and 'id="tab-exports"' in page
    for lab_wide in ("tools", "jobs", "people", "server"):
        assert f'id="tab-{lab_wide}"' not in page
    assert 'id="printer-panel"' not in page and 'href="http://testserver/settings"' in page
    assert 'id="pref-name"' not in page and "Signed in on the lab server as" in page  # the paired name, not editable
    assert "Smith Lab" in here.get("/jobs").text


def test_a_client_stops_when_its_app_is_gone(monkeypatch):
    """MISTER PLIS started by the client app stops once the app is gone, instead of syncing beside the next one."""
    import os
    import threading

    from mister_plis.sync import client as sync_client

    assert sync_client.process_alive(os.getppid()) and not sync_client.process_alive(0)
    gone = threading.Event()
    sync_client.watch_shell(os.getpid(), gone.set, every=0.01)  # not this process's parent: as if the app were gone
    assert gone.wait(2)


def test_tools_synced_before_the_server_named_its_bundled_ones(computer):
    """Tools synced by an older version (no tool_order / tool_bundled in client.json) and not synced since: the sources
    MISTER PLIS bundles are known from bundled-tools.toml and come last, so the lab's tool of the same id stands in for
    theirs instead of failing as a duplicate."""
    from mister_plis.toolsources import bundled_list

    bundled = bundled_list()[0]["name"]
    for name in (bundled, "png_tools"):
        (computer.tools_dir / name).mkdir(parents=True)
    assert [p.name for p in computer.tool_folders()] == ["png_tools", bundled]
    assert bundled in computer.bundled_tools() and "png_tools" not in computer.bundled_tools()
    computer.update(tool_order=["png_tools"], tool_bundled=[])  # once the server has said, its word holds
    assert computer.bundled_tools() == set()


def test_a_module_whose_revision_names_polish_folders_reaches_the_computer(computer, server, monkeypatch):
    """A revision may name the lab's folders ("Protokoły/Metody"), and an HTTP header is Latin-1 only: the server sends
    it percent-encoded, the computer gets it back as it was (a 500 at every sync otherwise)."""
    from types import SimpleNamespace

    from mister_plis.modules import SyncSpec

    rev = "abc123:Protokoły/Metody,Protokoły/Odczynniki"
    got = {}
    spec = SyncSpec(revision=lambda s: rev, snapshot=lambda s: (rev, b"data"),
                    apply_snapshot=lambda s, r, data: got.update(rev=r, data=data.read_bytes()))
    specs = SimpleNamespace(sync_specs=lambda: [("notes", spec, None)])
    monkeypatch.setattr(server.sync_svc, "modules", specs)
    computer.modules = specs
    computer.pair("testserver", "Ola", "", "Ola's MacBook", "macOS")
    r = computer.sync_once()
    assert r["ok"], r
    assert got == {"rev": rev, "data": b"data"} and computer.state()["modules"] == {"notes": rev}
    assert not list(computer.dir.glob(".download-*"))  # the archive is fetched to disk, then removed
    assert computer.state()["server"]["version"]  # what the server runs is known (the app follows it)


def test_a_computer_shows_only_the_sign_in_until_it_is_paired(computer, server, client_app):
    """The first run of the app: every page leads to the Lab server page, which asks only to sign in; once paired, the
    pages are there (and stay, offline too). After *Stop syncing*, its jobs stay readable, but nothing new runs."""
    client = client_app(computer)
    for page in ("/", "/jobs", "/settings"):
        r = client.get(page, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/sync", page
    sync = client.get("/sync").text
    assert "Sign in with your account on the lab" in sync and 'id="sync-status" hidden' in sync
    assert "data-pairing" in sync and 'name="password" required' in sync  # no sidebar; the password is asked
    assert client.get("/api/version").status_code == 200 and client.get("/static/css/app.css").status_code == 200
    for refused in (client.get("/api/jobs"), client.post("/api/tools/toy-calc/run", json={"params": {}})):
        assert refused.status_code == 409 and refused.json()["pair"]  # nor any request, until paired
    computer.pair("testserver", "Ola", "", "Ola's MacBook", "macOS")
    assert client.get("/", follow_redirects=False).status_code == 200 and client.get("/api/jobs").status_code == 200
    assert 'id="sync-status" hidden' not in client.get("/sync").text and "data-pairing" not in client.get("/sync").text
    computer.unpair()
    assert client.get("/", follow_redirects=False).status_code == 200 and client.get("/api/jobs").status_code == 200
    assert client.get("/settings", follow_redirects=False).status_code == 303
    assert client.post("/api/tools/toy-calc/run", json={"params": {}}).status_code == 409


def test_a_computer_cant_pair_before_the_server_is_set_up(computer, server, client, monkeypatch):
    """A server not set up yet has no accounts nor tools of its lab: a computer is refused, and its hello says so (the
    app's Lab server page shows it as not set up)."""
    from mister_plis import labsetup, setupcode

    monkeypatch.setattr(labsetup, "is_new", lambda data_path=None: True)
    monkeypatch.setattr(setupcode, "needed", lambda request: False)  # as from the server's own computer (no code asked)
    assert client.get("/api/sync/v1/hello").json()["set_up"] is False
    r = client.post("/api/sync/v1/pair", json={"name": "Ola", "device": "Ola's MacBook"})
    assert r.status_code == 409 and "isn't set up yet" in r.json()["error"]
    with pytest.raises(Exception, match="isn't set up yet"):
        computer.pair("testserver", "Ola", "", "Ola's MacBook", "macOS")
    assert not computer.paired and server.sync_svc.devices.list() == []


def test_labels_wait_in_the_queue_while_the_server_cant_be_reached(computer, server, client, monkeypatch):
    """Labels from a computer that can't reach the server wait in its queue, print at the next sync (once, even when
    sent twice), wait for the person when kept too long, and can be removed."""
    from mister_plis.sync import client as sync_client

    printed: list[dict] = []
    monkeypatch.setattr(server.sync_svc, "print_labels", lambda body: printed.append(body) or "Printed 1 label.")
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    real = computer.connect
    body = {"labels": [{"name": "Tris 1 M"}], "options": {"tape_mm": 12}}

    assert computer.print_labels(body) == "Printed 1 label." and len(printed) == 1  # reachable: at once

    computer.connect = lambda address, token: real("http://nowhere:1", token)  # the network is gone
    assert "wait in the queue" in computer.print_labels(body)
    assert "wait in the queue" in computer.print_labels({"labels": [{"name": "NaCl"}, {"name": "NaCl"}]})
    q = computer.queue()
    assert [(i["kind"], i["count"], i["title"], i["state"]) for i in q] == [("label", 1, "Tris 1 M", "waiting"),
                                                                              ("label", 2, "NaCl", "waiting")]
    assert computer.status()["labels"] == 2 and computer.status()["queued"] == 2
    assert len(printed) == 1
    r = computer.sync_once()  # out of reach: said calmly on the page (offline), still in last_error for the app's tray
    st = computer.status()
    assert r.get("offline") and st["offline"] and st["offline_why"] and "can't be reached" in st["last_error"]

    computer.label_action(q[1]["id"], "remove")
    with pytest.raises(sync_client.ToolError):
        computer.label_action(q[1]["id"], "print")
    computer.connect = real
    assert computer.sync_once()["ok"] and not computer.status()["offline"]
    assert len(printed) == 2 and printed[1]["labels"] == [{"name": "Tris 1 M"}] and printed[1]["id"] == q[0]["id"]
    assert computer.queue() == []

    # the answer was lost: the same print sent again isn't printed twice
    r = client.post("/api/sync/v1/labels", json={**printed[1]},
                    headers={"Authorization": f"Bearer {computer._token()}"})
    assert r.status_code == 200 and r.json()["duplicate"] and len(printed) == 2

    # kept longer than half a day: held until the person says print anyway
    computer.queue_labels({"labels": [{"name": "Old"}], "id": "old1"})
    computer._label_set("old1", at=time.time() - sync_client.LABEL_STALE - 60)
    computer.sync_once()
    assert [i["state"] for i in computer.queue()] == ["held"] and len(printed) == 2
    computer.label_action("old1", "print")
    computer.sync_once()
    assert computer.queue() == [] and len(printed) == 3


def test_feedback_from_a_computer_reaches_the_labs_list_once(computer, server, client):
    """Feedback written on a computer goes onto the lab's Feedback list, under the device's person: at once when the
    server answers, else with the next sync; sent twice (a lost answer), it is kept once."""
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    real = computer.connect
    assert computer.send_feedback("bug", "Drop doesn't work", user="someone", page="/tool/x", where="Tools / X") is True
    items = server.feedback.all()
    assert [(i["text"], i["user"], i["page"], i["device"]) for i in items] == [("Drop doesn't work", "Ola", "/tool/x", "Ola's MacBook")]

    computer.connect = lambda address, token: real("http://nowhere:1", token)  # the network is gone
    assert computer.send_feedback("idea", "Print notes") is False
    assert [(i["kind"], i["title"], i["state"]) for i in computer.queue()] == [("feedback", "Print notes", "waiting")]
    with pytest.raises(Exception, match="few words"):
        computer.send_feedback("idea", "  ")
    waiting = computer.state()["feedback"][0]
    computer.connect = real
    assert computer.sync_once()["ok"] and computer.queue() == []
    assert [i["text"] for i in server.feedback.all()] == ["Print notes", "Drop doesn't work"]

    r = client.post("/api/sync/v1/feedback", json=waiting, headers={"Authorization": f"Bearer {computer._token()}"})
    assert r.status_code == 200 and r.json()["id"] == waiting["id"] and len(server.feedback.all()) == 2


def test_a_label_the_server_cant_print_waits_for_the_person(computer, server, client, monkeypatch, client_app):
    from mister_plis.errors import ToolError

    def broken(body):
        raise ToolError("No label printer is set up.")

    monkeypatch.setattr(server.sync_svc, "print_labels", broken)
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    computer.queue_labels({"labels": [{"name": "EDTA"}], "id": "e1"})
    computer.sync_once()
    [item] = computer.queue()
    assert item["state"] == "failed" and "printer" in item["message"]
    computer.sync_once()  # not tried again by itself
    assert computer.queue()[0]["state"] == "failed"
    st = computer.status()
    assert st["conflicts"] == 1  # a refused print waits for the person: counted for the app's tray
    r = client_app(computer).post("/api/client/queue/label", json={"id": "e1", "action": "remove"})
    assert r.status_code == 200 and r.json()["items"] == []


def test_the_queue_lists_jobs_to_run_and_to_send(computer, server, client_app):
    """/api/client/queue: what waits for the server, oldest first — a job to send, a job kept for the server to run."""
    from mister_plis.registry import registry

    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    done = run_on(computer.jobs)
    tool = registry.get("toy-table")
    up = computer.jobs.uploads.save("run1.csv", io.BytesIO(CSV.encode()))
    rows = tool.suggesters["samples"]([up], {})
    waiting = computer.jobs.submit(tool, {"files": [up.id], "samples": rows}, prefs={"name": "Ola"}, keyword="later",
                                   start=False)
    client = client_app(computer)
    items = client.get("/api/client/queue").json()["items"]
    kinds = {(i["kind"], i["id"], i["state"]) for i in items}
    assert kinds == {("sync", done.id, "waiting"), ("run", waiting.id, "waiting")}
    assert client.get("/api/client/status").json()["queued"] == 2
    assert client.post("/api/client/queue/label", json={"id": "nope", "action": "print"}).status_code == 422


def test_a_computer_paired_before_the_lab_had_accounts_must_sign_in(computer, server, accounts_on, monkeypatch):
    """Paired by a name alone (no accounts then); once the lab has accounts, the server refuses it, and the computer is
    back at the sign-in with the reason and the server's address kept; signing in with an account works again."""
    with monkeypatch.context() as m:
        m.setattr(server.sync_svc.accounts, "any", lambda: False)  # the lab before its accounts
        computer.pair("testserver", "Ola", "", "Ola's MacBook", "macOS")
    assert computer.paired
    r = computer.sync_once()  # the lab has accounts now (accounts_on)
    assert r.get("signed_out") and "before the lab had accounts" in r["error"]
    st = computer.status()
    assert not st["paired"] and st["server"] == "http://testserver" and "Sign in again" in st["last_error"]
    assert not st["offline"]  # refused is a real problem: shown in red, not as out of reach
    computer.pair("testserver", "Mo Member", "member-password", "Ola's MacBook", "macOS")
    assert computer.sync_once()["ok"] and computer.status()["person"] == "Mo Member"
    computer.unpair()


def test_a_computer_paired_with_another_lab_holds_what_it_made_for_the_first(computer, server, monkeypatch):
    """Labels queued for one lab's server aren't printed by another one the computer is paired with next: they wait
    until the person sends them (or removes them)."""
    printed: list[dict] = []
    monkeypatch.setattr(server.sync_svc, "print_labels", lambda body: printed.append(body) or "Printed 1 label.")
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    computer.queue_labels({"labels": [{"name": "Tris"}], "id": "t1"})
    computer.update(server={**computer.state()["server"], "instance_id": "the-other-lab"})  # as if paired elsewhere
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    st = computer.status()
    assert st["held"]["from"] == "the-other-lab" and st["held"]["labels"] == 1
    assert computer.sync_once()["ok"] and printed == []  # not sent to this lab by itself
    computer.release_held("send")
    assert computer.sync_once()["ok"] and len(printed) == 1 and not computer.status()["held"]


def test_a_server_that_syncs_another_way_is_still_followed(computer, server, monkeypatch):
    """Another SYNC_API: the sync stops, but the version the server runs is known first (the client app installs it),
    and the status says which side needs the update."""
    from mister_plis import updater
    from mister_plis.sync import client as sync_client

    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    monkeypatch.setitem(updater.RUNNING, "commit", "c" * 40)
    monkeypatch.setattr(sync_client, "SYNC_API", sync_client.SYNC_API - 1)  # this computer is the older one
    r = computer.sync_once()
    st = computer.status()
    assert not r["ok"] and st["update_needed"] == "app" and st["server_commit"] == "c" * 40
    monkeypatch.setattr(sync_client, "SYNC_API", sync_client.SYNC_API + 1)
    assert computer.sync_once()["ok"] and computer.status()["update_needed"] == ""


def test_a_forged_job_is_made_safe_before_anyone_sees_it(computer, server, client):
    """A computer's job record may carry anything; the server keeps what its results are and makes again
    what they show — no raw HTML, Markdown drawn again from its text, file links only to the job's own files, no
    date to come, no colleague's upload — and another person's device can't read it."""
    import time as _time

    from mister_plis.jobstore import write_json

    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    job = run_on(computer.jobs)
    colleague = server.uploads.save("theirs.csv", io.BytesIO(b"a,b\n1,2\n"))
    rec = computer.jobs.store.read(job.id)
    kept = len(rec["outputs"])
    rec["outputs"] += [{"kind": "html", "html": "<form action='https://evil.example'><input name=password></form>"},
                       {"kind": "alert", "level": "bogus", "html": "<b>sneaky</b>", "md": "<script>alert(1)</script> hi"},
                       {"kind": "image", "url": "https://evil.example/x.png", "name": "x.png"},
                       {"kind": "file", "url": f"/api/jobs/{job.id}/files/../../secrets/x", "name": "x"}]
    rec["created"] = rec["finished"] = _time.time() + 10**7  # on top of every list for months
    rec["inputs"] = {**rec.get("inputs", {}), "stolen": [{"id": colleague.id, "name": "theirs.csv", "kept": True,
                                                         "path": "inputs/stolen/theirs.csv"}]}
    write_json(job.workdir / "job.json", rec)
    assert computer.sync_once()["ok"]
    there = server.jobs.store.read(job.id)
    shown = there["outputs"][kept:]
    assert [o["kind"] for o in shown] == ["text", "alert"]  # the raw HTML as text; the links elsewhere gone
    assert "<form" not in json.dumps(shown) and "&lt;script&gt;" in shown[1]["html"] and shown[1]["level"] == "info"
    assert there["created"] <= _time.time() and there["finished"] <= _time.time()
    assert "stolen" not in there["inputs"] or not there["inputs"]["stolen"]
    # another person's computer can't read it (nor its files)
    other = TestClient(server.app)
    token = other.post("/api/sync/v1/pair", json={"name": "Bob", "device": "Bob's PC"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert other.get(f"/api/sync/v1/jobs/{job.id}", headers=headers).status_code == 404
    rel = next(o["url"] for o in there["outputs"] if o.get("url")).split("/files/", 1)[1]
    assert other.get(f"/api/sync/v1/jobs/{job.id}/files/{rel}", headers=headers).status_code == 404
    assert TestClient(server.app).get(f"/api/sync/v1/jobs/{job.id}",
                                      headers={"Authorization": f"Bearer {computer._token()}"}).status_code == 200


def test_a_computer_may_have_only_so_many_uploads_open(computer, server):
    """Unfinished uploads per device are capped (count and size); a piece goes to disk as it arrives."""
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    c = TestClient(server.app)
    c.headers["Authorization"] = f"Bearer {computer._token()}"
    started = [c.post("/api/sync/v1/uploads", json={"name": f"f{i}", "size": 10, "sha256": "0" * 64}) for i in range(6)]
    assert [r.status_code for r in started] == [200] * 5 + [429]
    uid = started[0].json()["id"]
    assert c.put(f"/api/sync/v1/uploads/{uid}", params={"offset": 0}, content=b"x" * 11).status_code == 422  # more than said
    r = c.put(f"/api/sync/v1/uploads/{uid}", params={"offset": 0}, content=b"x" * 4)
    assert r.status_code == 200 and r.json()["offset"] == 4
    assert c.put(f"/api/sync/v1/uploads/{uid}", params={"offset": 2}, content=b"y").status_code == 409  # not where it is


def test_a_new_password_ends_the_accounts_computers(computer, server, accounts_on):
    """A password reset (or changed) removes the account's paired computers; a temporary password can't pair; a
    computer unused for half a year is forgotten."""
    from mister_plis.sync import devices as devices_mod

    computer.pair("http://testserver", "Mo Member", "member-password", "Mo's computer")
    admin = accounts_on("Ada Admin")
    r = admin.post("/api/accounts/reset", json={"name": "Mo Member"})
    assert r.status_code == 200
    assert computer.sync_once().get("signed_out")
    with pytest.raises(Exception, match="Choose your own password first"):
        computer.pair("http://testserver", "Mo Member", r.json()["password"], "Mo's computer")
    token, dev = server.sync_svc.devices.add("Old PC", "Ada Admin", "", "member")
    items = server.sync_svc.devices._all()
    for d in items:
        if d["id"] == dev["id"]:
            d["added"] = d["last_seen"] = time.time() - (devices_mod.UNUSED_DAYS + 1) * 86400
    server.sync_svc.devices._save(items)
    assert server.sync_svc.devices.lookup(token) is None and dev["id"] not in {d["id"] for d in server.sync_svc.devices.list()}


def test_a_damaged_job_or_a_tools_packages_dont_stop_the_sync(computer, server, client, monkeypatch):
    """A job whose files arrive damaged is fetched again at the next sync while the jobs after it still come; a tool
    source whose packages can't be installed is noted and tried again later, not at every sync — the sync goes on."""
    from test_backup import _run

    from mister_plis.sync import client as sync_client

    computer.pair("http://testserver", "Zofia Synch", "", "Zofia's PC")
    computer.sync_once()
    first = _run(client, computer.dir.parent, keyword="first", name="Zofia Synch")
    second = _run(client, computer.dir.parent, keyword="second", name="Zofia Synch")
    check = sync_client.manifest.check
    monkeypatch.setattr(sync_client.manifest, "check",
                        lambda part, files: "bad" if part.name == f".{first['id']}.sync-partial" else check(part, files))
    r = computer.sync_once()
    assert r["ok"] and r["problems"] and computer.state()["last_error"], r
    assert computer.jobs.get(first["id"]) is None and computer.jobs.get(second["id"]) is not None
    assert computer.state()["retry_jobs"] == [first["id"]]
    monkeypatch.setattr(sync_client.manifest, "check", check)
    r = computer.sync_once()
    assert r["ok"] and not r["problems"] and computer.jobs.get(first["id"]) is not None
    assert computer.state()["retry_jobs"] == [] and computer.state()["last_error"] == ""

    call = computer._call

    def with_requirements(c, method, path, **kw):
        d = call(c, method, path, **kw)
        if path == "/tools":
            d["sources"][0]["requirements"] = "needs-a-package"
        return d

    tries = []

    def fails(name):
        tries.append(name)
        raise sync_client.ToolError(f"The packages of the tool source {name} couldn't be installed: no")

    monkeypatch.setattr(computer, "_call", with_requirements)
    monkeypatch.setattr(computer, "install_packages", fails)
    for _ in range(2):
        r = computer.sync_once()
        assert r["ok"] and "couldn't be installed" in computer.state()["last_error"], r
    assert len(tries) == 1  # not again at the next sync
    st = computer.state()
    name = next(iter(st["tool_pip_failed"]))
    st["tool_pip_failed"][name]["at"] = 0
    computer.save(st)
    monkeypatch.setattr(computer, "install_packages", lambda name: tries.append(name))
    r = computer.sync_once()
    assert r["ok"] and len(tries) == 2 and computer.state()["last_error"] == "" and not computer.state()["tool_pip_failed"]
