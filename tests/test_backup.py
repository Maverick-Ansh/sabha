"""Box reports: desk jobs and the box status are copied to the drive's HF dataset, so results outlive a Kaggle
session (12 h, then /kaggle/working is gone). No network: a fake hub API records the commits.

    python tests/test_backup.py
"""
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sabha import drive as drive_mod  # noqa: E402
from sabha.desk import Desk  # noqa: E402
from sabha.drive import HFSync  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class FakeApi:
    def __init__(self):
        self.commits = []

    def create_commit(self, repo_id, repo_type, operations, commit_message):
        self.commits.append({"msg": commit_message, "files": {op.path_in_repo: op.path_or_fileobj for op in operations}})

    def create_repo(self, *a, **k):
        pass


def make_sync():
    sync = HFSync(SimpleNamespace(settings={"hf_token": "hf_fake", "drive_repo": "me/sabha-drive"}))
    sync._api = FakeApi()
    sync.state.update(linked=True, repo="me/sabha-drive")
    return sync


def main():
    tmp = Path(tempfile.mkdtemp())

    # ---- mirror(): one commit, only what changed
    sync = make_sync()
    a = tmp / "a.txt"
    a.write_text("first", "utf-8")
    n = sync.mirror({"desk/j/a.txt": a, "box/status.json": b'{"x": 1}', "desk/j/missing.md": tmp / "nope.md"}, "m")
    check("first copy sends both files, skips one not written yet", n == 2 and len(sync._api.commits) == 1)
    check("nothing changed -> no commit", sync.mirror({"desk/j/a.txt": a, "box/status.json": b'{"x": 1}'}, "m") == 0
          and len(sync._api.commits) == 1)
    time.sleep(0.02)
    a.write_text("second, longer", "utf-8")
    n = sync.mirror({"desk/j/a.txt": a, "box/status.json": b'{"x": 1}'}, "m")
    check("a changed file goes again, the same bytes do not", n == 1 and list(sync._api.commits[-1]["files"]) == ["desk/j/a.txt"])
    old = drive_mod.MIRROR_MAX_BYTES
    drive_mod.MIRROR_MAX_BYTES = 5
    big = tmp / "big.csv"
    big.write_text("0123456789", "utf-8")
    check("a file over the size cap stays on the box", sync.mirror({"desk/j/out/big.csv": big}, "m") == 0)
    drive_mod.MIRROR_MAX_BYTES = old
    nosync = HFSync(SimpleNamespace(settings={}))
    nosync.mirror_later({"x": b"1"}, "m")  # no token: nothing to do, no error
    check("no token -> mirror_later is a no-op", nosync.state["error"] == "")

    # ---- Desk.backup(): the job's results, never its signing key
    sync = make_sync()
    sync.mirror_later = lambda items, msg: sync.mirror(items, msg)  # run in this thread for the test
    data = tmp / "data"
    hub = SimpleNamespace(cfg=SimpleNamespace(data_dir=data), drive=SimpleNamespace(sync=sync))
    desk = Desk(hub)
    jid = "dj_test"
    d = desk.dir(jid)
    (d / "work" / "out").mkdir(parents=True)
    job = {"id": jid, "title": "Audit", "key": "SECRET-KEY-123", "status": "running", "phase": "working", "created": 1}
    (d / "job.json").write_text(json.dumps(job), "utf-8")
    (d / "report.md").write_text("# Audit\n", "utf-8")
    (d / "findings.jsonl").write_text('{"id": "F1"}\n', "utf-8")
    (d / ".seal").write_text("SECRET-KEY-123", "utf-8")
    (d / "work" / "out" / "dups.csv").write_text("a,b\n1,2\n", "utf-8")
    (d / "work" / "scratch.py").write_text("print(1)", "utf-8")
    desk.backup(job)
    files = sync._api.commits[-1]["files"] if sync._api.commits else {}
    check("report, findings and out/ files are copied", {f"desk/{jid}/report.md", f"desk/{jid}/findings.jsonl",
                                                          f"desk/{jid}/out/dups.csv", f"desk/{jid}/job.json"} <= set(files))
    check("the job's key and .seal never leave the box", b"SECRET-KEY-123" not in files.get(f"desk/{jid}/job.json", b"")
          and not any(k.endswith(".seal") for k in files))
    check("scratch work outside out/ is not copied", not any("scratch.py" in k for k in files))
    desk.backup(job)
    check("a second backup with no change sends nothing new", len(sync._api.commits) == 1)

    # ---- box/status.json: address without the token
    (data / "link.txt").write_text("https://abc.trycloudflare.com/#token=SECRET\n", "utf-8")
    desk.jobs[jid] = job
    st = desk.box_status()
    check("status has the address but not the token", st["link"] == "https://abc.trycloudflare.com/" and "SECRET" not in json.dumps(st))
    check("status lists the job without its key", st["jobs"][0]["id"] == jid and "key" not in st["jobs"][0])

    # ---- a backup that fails must not stop the job
    class Boom:
        def token(self):
            raise RuntimeError("hub down")
    hub.drive.sync = Boom()
    try:
        desk.backup(job)
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    check("a failing backup does not raise into the job loop", ok)
    asyncio.run(asyncio.sleep(0))

    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
