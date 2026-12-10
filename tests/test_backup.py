"""Result file names (date, who, keyword) and copying results to the backup folder."""

import os
import time
from datetime import date
from pathlib import Path

import pytest

CSV = "sample,value\nwt,0.247\nwt,0.251\n"  # for the test tool toy-table (tests/fixtures/toolsource)


def _run(client, tmp_path, keyword="", name=""):
    csv = tmp_path / "run1.csv"
    csv.write_text(CSV, encoding="utf-8")
    with csv.open("rb") as f:
        up = client.post("/api/uploads", files={"file": ("run1.csv", f, "text/csv")}).json()
    rows = client.post("/api/tools/toy-table/suggest/samples", json={"files": [up["id"]]}).json()["result"]
    client.cookies.clear()
    client.cookies.set("lang", "en")
    if name:
        client.cookies.set("name", name)
    try:
        job = client.post("/api/tools/toy-table/run", json={"params": {"files": [up["id"]], "samples": rows}, "keyword": keyword}).json()
    finally:
        client.cookies.clear()
        client.cookies.set("lang", "en")
    assert job["status"] == "done", job
    return job


def _downloads(job):
    return [o.get("download", o)["name"] for o in job["outputs"] if o["kind"] in ("table", "file", "image")]


def test_file_names_have_date_name_and_keyword(client, tmp_path):
    job = _run(client, tmp_path, keyword="WT vs mutant / 2nd", name="Anna  Kowalska")
    prefix = f"{date.today():%Y-%m-%d}_Anna-Kowalska_WT-vs-mutant-2nd_"
    names = _downloads(job)
    assert names and all(n.startswith(prefix) for n in names), names
    assert job["user"] == "Anna Kowalska" and job["keyword"] == "WT vs mutant / 2nd"
    # the file is stored under that name, so the download has it too
    t = next(o for o in job["outputs"] if o["kind"] == "table")
    r = client.get(t["download"]["url"] + "?download=1")
    assert r.status_code == 200 and "Anna-Kowalska" in r.headers["content-disposition"]
    assert "Anna-Kowalska_WT-vs-mutant-2nd_" in client.get(job["report"]).headers["content-disposition"]
    # everyone's jobs are listed for everyone
    listed = client.get("/api/jobs").json()["jobs"]
    assert any(j["id"] == job["id"] and j["user"] == "Anna Kowalska" for j in listed)


def test_file_names_without_name_or_keyword(client, tmp_path):
    names = _downloads(_run(client, tmp_path))
    assert names and all(n.startswith(f"{date.today():%Y-%m-%d}_") and "__" not in n for n in names), names


def test_backup_settings_are_checked(client, tmp_path):
    from mister_plis.app import backups

    try:
        assert client.post("/api/lab", json={"backup_dir": "relative/path"}).status_code == 422
        assert client.post("/api/lab", json={"backup_dir": str(tmp_path / "missing")}).status_code == 422
        assert client.post("/api/lab", json={"backup_dir": str(backups.data_path / "jobs")}).status_code == 422
        assert client.post("/api/lab", json={"backup_dir": str(tmp_path), "backup_after_days": 5}).status_code == 422
        assert client.post("/api/lab", json={"backup_dir": str(tmp_path), "backup_after_days": None}).status_code == 422
        r = client.post("/api/lab", json={"backup_dir": str(tmp_path), "backup_after_days": 3})
        assert r.status_code == 200 and r.json()["backup_dir"] == str(tmp_path.resolve()) and r.json()["backup_after_days"] == 3
        page = client.get("/settings").text
        assert 'id="backup-dir"' in page and str(tmp_path.resolve()) in page
    finally:
        backups.update("", 1)
    assert client.post("/api/lab/backup").status_code == 422  # no folder set


@pytest.fixture
def backup_dir(tmp_path):
    from mister_plis.app import backups

    folder = tmp_path / "backup"
    folder.mkdir()
    backups.update(str(folder), 1)
    yield folder
    backups.update("", 1)


def test_backup_after_delay_and_cleanup_waits(client, tmp_path, backup_dir):
    from mister_plis.app import backups, jobs

    job_d = _run(client, tmp_path, keyword="light", name="Anna Kowalska")
    job = jobs.get(job_d["id"])
    assert backups.run().copied == 0 and not job.backed_up  # finished just now, the delay is 1 day
    # an old job that isn't backed up yet survives cleanup
    job.finished -= 2 * 86400
    jobs.cleanup(0, 10**9, keep=backups.pending)
    assert jobs.get(job.id) and job.workdir.is_dir()
    assert backups.info()["waiting"] >= 1

    status = backups.run()
    assert status.copied >= 1 and not status.last_error and job.backed_up
    person = backup_dir / "Anna Kowalska"
    [folder] = [d for d in person.iterdir() if job.id in d.name]
    assert folder.name.startswith(f"{date.today():%Y-%m-%d}_Anna-Kowalska_light Toy averages")
    files = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}  # the v1 backup (P3)
    assert {"README.md", "results.xlsx", "report.pdf", "mister-plis/job.json", "mister-plis/manifest.json"} <= files
    kept = {Path(f).name for f in files if f.startswith(("files/", "mister-plis/out/"))}
    assert set(_downloads(job_d)) <= kept  # every result file is there (table downloads under mister-plis/out)
    info = (folder / "README.md").read_text(encoding="utf-8")
    assert "| Run by | Anna Kowalska |" in info and "run1.csv" in info and "| Keyword | light |" in info
    assert not list(person.glob("*.partial"))
    # backed up → the next cleanup may delete it; the flag survives a restart
    assert '"backed_up":' in (job.workdir / "job.json").read_text(encoding="utf-8")
    jobs.cleanup(0, 10**9, keep=backups.pending)
    assert jobs.get(job.id) is None


def test_backup_now_ignores_delay(client, tmp_path, backup_dir):
    from mister_plis.app import jobs

    job_d = _run(client, tmp_path)
    r = client.post("/api/lab/backup").json()
    assert r["status"]["copied"] >= 1 and r["waiting"] == 0
    assert jobs.get(job_d["id"]).backed_up
    assert any(job_d["id"] in d.name for d in (backup_dir / "No name").iterdir())


def test_unavailable_backup_folder_keeps_results(client, tmp_path, backup_dir):
    from mister_plis.app import backups, jobs

    job_d = _run(client, tmp_path)
    gone = Path(str(backup_dir) + "-unmounted")
    backup_dir.rename(gone)  # like a NAS that isn't mounted
    try:
        status = backups.run(everything=True)
        assert "not available" in status.last_error and not jobs.get(job_d["id"]).backed_up
        jobs.get(job_d["id"]).finished = time.time() - 30 * 86400
        jobs.cleanup(0, 10**9, keep=backups.pending)
        assert jobs.get(job_d["id"])
    finally:
        gone.rename(backup_dir)


def test_an_empty_folder_where_the_backup_was_is_never_trusted(client, tmp_path, backup_dir):
    """The NAS isn't mounted: its mount point is there, empty. Nothing is copied into it, and no job whose backup is
    on the NAS is deleted because of it."""
    import json

    from mister_plis import backup
    from mister_plis.app import backups, jobs

    marker = json.loads((backup_dir / backup.MARKER).read_text(encoding="utf-8"))  # written when the folder was chosen
    assert marker["instance"] == backups.instance_id()
    done, new = _run(client, tmp_path), _run(client, tmp_path)
    assert backups.run(everything=True).copied >= 1 and jobs.get(done["id"]).backed_up
    jobs.get(new["id"]).backed_up = None
    nas = Path(str(backup_dir) + "-nas")
    backup_dir.rename(nas)
    backup_dir.mkdir()  # the empty mount point
    try:
        status = backups.run(everything=True)
        assert "doesn't look like ours" in status.last_error and status.copied == 0 and not list(backup_dir.iterdir())
        assert backups.folder_problem() and client.get("/api/lab").json()["status"]["last_error"]
        for j in (done, new):
            jobs.get(j["id"]).created -= 30 * 86400
        jobs.cleanup(86400, 10**9, keep=backups.pending)
        assert jobs.get(done["id"]) and jobs.get(done["id"]).backed_up and jobs.get(new["id"])
    finally:
        backup_dir.rmdir()
        nas.rename(backup_dir)
    # a folder chosen before the marker existed is still ours when it holds our backups (its catalogue says so)
    (backup_dir / backup.MARKER).unlink()
    backups.catalogue.rows(rescan=True)
    assert backups.folder_problem() == "" and (backup_dir / backup.MARKER).is_file()
    # a folder there that isn't a job's backup (a copy of the settings) is read once, not at every look
    (backup_dir / "MISTER PLIS settings" / "2026-12-01 settings").mkdir(parents=True)
    backups.catalogue.rows()
    index = backup_dir / backup.CATALOGUE
    os.utime(index, (1_000_000_000, 1_000_000_000))
    backups.catalogue.rows()
    assert index.stat().st_mtime == 1_000_000_000
    # another server's backup folder is refused when it is chosen
    other = tmp_path / "other"
    other.mkdir()
    (other / backup.MARKER).write_text(json.dumps({**marker, "instance": "someone-else"}), encoding="utf-8")
    assert "another MISTER PLIS server" in client.post("/api/lab", json={"backup_dir": str(other)}).json()["error"]
    jobs.cleanup(86400, 10**9, keep=backups.pending)
    assert jobs.get(done["id"]) is None  # the NAS is back and its backup checks out: it may go now


def test_one_job_that_cant_be_backed_up_doesnt_stop_the_others(client, tmp_path, backup_dir, monkeypatch):
    from mister_plis import backup
    from mister_plis.app import backups, jobs

    bad, good = _run(client, tmp_path), _run(client, tmp_path)
    real = backup.copy_job
    monkeypatch.setattr(backup, "copy_job", lambda job, root, lab="": (_ for _ in ()).throw(ValueError("odd cell"))
                        if job.id == bad["id"] else real(job, root, lab))
    status = backups.run(everything=True)
    assert status.failed == [bad["id"]] and bad["id"] in status.last_error and "odd cell" in status.last_error
    assert jobs.get(good["id"]).backed_up and not jobs.get(bad["id"]).backed_up and backups.status is status


def test_a_new_backup_is_checked_before_it_replaces_the_old_one(client, tmp_path, backup_dir, monkeypatch):
    from mister_plis import backup
    from mister_plis.app import jobs

    job = jobs.get(_run(client, tmp_path)["id"])
    folder = backup.copy_job(job, backup_dir)
    real = backup._manifest
    monkeypatch.setattr(backup, "_manifest", lambda part, rec: {**real(part, rec), "files": [
        {**e, "sha256": "0" * 64} for e in real(part, rec)["files"]]})  # the new copy doesn't check out
    with pytest.raises(OSError):
        backup.copy_job(job, backup_dir)
    assert backup.verify(folder)[0] and not list(folder.parent.glob("*.old")) and not list(folder.parent.glob("*.partial"))


def test_a_failed_job_s_input_files_are_backed_up_before_it_goes(client, tmp_path, backup_dir):
    from mister_plis.app import backups, jobs

    job = jobs.get(_run(client, tmp_path, name="Failed Tester")["id"])
    job.status, job.outputs, job.error = "failed", [], "Something went wrong"
    job.save_meta()
    assert backups.pending(job)  # its input file exists nowhere else
    job.created -= 30 * 86400
    jobs.cleanup(86400, 10**9, keep=backups.pending)
    assert jobs.get(job.id)
    backups.run(everything=True)
    [folder] = [d for d in (backup_dir / "Failed Tester").iterdir() if job.id in d.name]
    assert any(p.name.endswith("run1.csv") for p in (folder / "mister-plis" / "inputs").rglob("*"))
    jobs.cleanup(86400, 10**9, keep=backups.pending)
    assert jobs.get(job.id) is None


def test_a_job_folder_whose_record_cant_be_read_is_never_deleted(client, tmp_path):
    import os

    from mister_plis.app import jobs

    broken = jobs.root / "20200101-000000-abcdef"
    broken.mkdir()
    (broken / "job.json").write_text("{not json", encoding="utf-8")
    os.utime(broken, (time.time() - 400 * 86400,) * 2)
    jobs.cleanup(86400, 10**9)
    assert (broken / "job.json").is_file() and any(p.startswith(broken.name) for p in jobs.store.problems)
    stray = jobs.root / "20200101-000000-fedcba"  # a folder with no record at all: an unfinished copy, say
    stray.mkdir()
    os.utime(stray, (time.time() - 400 * 86400,) * 2)
    jobs.cleanup(86400, 10**9)
    assert not stray.exists()
    import shutil

    shutil.rmtree(broken)


def test_clear_history_backs_up_the_ticked_ones_first(client, tmp_path, backup_dir):
    from mister_plis.app import jobs

    a, b, c = (_run(client, tmp_path, name="Clear Tester", keyword=k) for k in ("a", "b", "c"))
    other = _run(client, tmp_path, name="Someone Else")
    from mister_plis.app import backups

    backups._copy(jobs.get(c["id"]), backup_dir)  # already copied (a mark alone wouldn't do: the copy must be there)
    assert client.get("/api/history/clear?scope=mine").status_code == 422  # no name → no "mine"
    client.cookies.set("name", "Clear Tester")
    try:
        pre = client.get("/api/history/clear?scope=mine").json()
        assert pre["count"] == 3 and pre["backups_on"] and {j["id"] for j in pre["unbacked"]} == {a["id"], b["id"]}
        assert client.get("/api/history/clear?scope=all").json()["count"] >= 4
        late = _run(client, tmp_path, name="Clear Tester", keyword="late")  # finished while the dialog was open
        jobs.get(late["id"]).finished = pre["at"] + 1
        client.cookies.set("name", "Clear Tester")
        r = client.post("/api/history/clear", json={"scope": "mine", "before": pre["at"], "backup": [a["id"]]}).json()
    finally:
        client.cookies.clear()
        client.cookies.set("lang", "en")
    assert r == {"deleted": 3, "backed_up": 1, "kept": 0, "error": ""}
    assert all(jobs.get(j["id"]) is None for j in (a, b, c)) and jobs.get(other["id"])
    assert jobs.get(late["id"])  # it wasn't offered a copy, so it isn't deleted
    copied = [d.name for d in (backup_dir / "Clear Tester").iterdir()]
    assert any(a["id"] in n for n in copied) and not any(b["id"] in n for n in copied)
    assert not any(j["id"] == a["id"] for j in client.get("/api/jobs").json()["jobs"])


def test_clear_history_keeps_what_it_could_not_back_up(client, tmp_path, backup_dir):
    from mister_plis.app import jobs

    a, b = _run(client, tmp_path, name="Unmounted Tester"), _run(client, tmp_path, name="Unmounted Tester")
    gone = Path(str(backup_dir) + "-unmounted")
    backup_dir.rename(gone)
    client.cookies.set("name", "Unmounted Tester")
    try:
        r = client.post("/api/history/clear", json={"scope": "mine", "backup": [a["id"]]}).json()
    finally:
        client.cookies.clear()
        client.cookies.set("lang", "en")
        gone.rename(backup_dir)
    assert r["deleted"] == 1 and r["kept"] == 1 and "not available" in r["error"]
    assert jobs.get(a["id"]) and jobs.get(b["id"]) is None
