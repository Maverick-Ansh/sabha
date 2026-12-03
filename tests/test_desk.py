"""Drive + desk tools + the hub's verifier + a desk job end to end (demo hub, no models).
  1. claim numbers and grounding: '4.2M' matches 4,213,977; '38%' matches 0.38; years and ordinals are skipped
  2. drive ingest: CSV, a workbook whose header sits under a title block, a Word file (text + its table)
  3. sql / data / docs commands; `finding` refuses a failing query and stores the real result
  4. verifier: an honest finding is verified, a made-up number is not, a changed file breaks reproducibility
  5. the hub: chunked upload, a desk job runs (demo worker), findings get verdicts, report.md is written
Run: python tests/test_desk.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
fails = []


def check(what, ok):
    print(("PASS " if ok else "FAIL ") + what, flush=True)
    if not ok:
        fails.append(what)


def wait(fn, secs, step=0.5):
    t0 = time.time()
    while time.time() - t0 < secs:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


def unit() -> None:
    from sabha import desk
    nums = desk.claim_numbers("Spend rose 38% to 4.2M in 2025, top 5 vendors; INV-0000012 and 1,204.50 rupees (300)")
    vals = [round(v, 2) for v, _, _ in nums]
    check("claim numbers skip years and ordinals", 2025.0 not in vals and 5.0 not in vals)
    check("claim numbers read 4.2M, 1,204.50, (300)", 4200000.0 in vals and 1204.5 in vals and -300.0 in vals)
    check("4.2M grounds on 4,213,977", desk.grounded(4.2e6, False, [4213977.0], "4.2M"))
    check("38% grounds on 0.38", desk.grounded(38, True, [0.3801], "38%"))
    check("1,204.50 does not ground on 1300", not desk.grounded(1204.5, False, [1300.0], "1,204.50"))


def drive_and_tools(tmp: Path) -> None:
    import polars as pl
    from sabha.drive import Drive
    data = tmp / "data"
    os.environ["SABHA_DRIVE"] = str(data / "drive")
    d = Drive(data)
    # csv
    pl.DataFrame({"region": ["N", "S", "N", "E"] * 250, "amount": [10.5, 20.0, 30.25, 5.0] * 250}).write_csv(tmp / "sales.csv")
    d.put_file(tmp / "sales.csv", push=False)
    # workbook with a title block above the header, numbers stored as text with commas
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "P&L"
    ws.append(["ACME Ltd. profit and loss"])
    ws.append(["all figures in INR"])
    ws.append([])
    ws.append(["Month", "Revenue", "Cost", "Notes"])
    for i in range(1, 13):
        ws.append([f"2025-{i:02d}", f"{100000 + i * 1000:,}", 60000 + i * 500, "ok" if i % 2 else ""])
    ws2 = wb.create_sheet("Headcount")
    ws2.append(["Team", "People"])
    ws2.append(["Ops", 12])
    ws2.append(["Sales", 7])
    wb.save(tmp / "pnl.xlsx")
    d.put_file(tmp / "pnl.xlsx", push=False)
    sys.path.insert(0, str(ROOT / "tests"))
    from make_ledger import write_docx
    write_docx(tmp / "policy.docx")
    d.put_file(tmp / "policy.docx", push=False)
    ok = wait(lambda: all(e.get("status") in ("ready", "failed") for e in d.index.values()) and len(d.index) == 3, 120)
    check("drive: three files ingested", bool(ok))
    for e in d.index.values():
        if e.get("status") == "failed":
            print("   ingest error:", e["name"], e.get("error"))
    pnl = d.index.get("pnl.xlsx", {})
    tabs = {t["name"]: t for t in pnl.get("tables", [])}
    check("workbook: one table per sheet", set(tabs) == {"pnl__p_l", "pnl__headcount"})
    cols = [c["name"] for c in tabs.get("pnl__p_l", {}).get("columns", [])]
    check("workbook: header found under the title block", cols[:3] == ["Month", "Revenue", "Cost"])
    rtype = next((c["type"] for c in tabs.get("pnl__p_l", {}).get("columns", []) if c["name"] == "Revenue"), "")
    check("workbook: '101,000' text became a number", "DOUBLE" in rtype or "INT" in rtype)
    pol = d.index.get("policy.docx", {})
    check("word: pages and its table", pol.get("pages", 0) >= 1 and len(pol.get("tables", [])) == 1)

    from sabha import desktools
    res = desktools.run_sql('SELECT region, round(sum(amount), 2) AS total FROM sales GROUP BY 1 ORDER BY 2 DESC')
    check("sql: group by over the csv", res.get("rows") and res["rows"][0] == ["N", 10187.5])
    res = desktools.run_sql('SELECT sum(Revenue) FROM pnl__p_l')
    check("sql: workbook revenue sums", res.get("rows") and abs(res["rows"][0][0] - 1278000) < 1)
    bad = desktools.run_sql("SELECT amout FROM sales")
    check("sql: a typo gets a hint", "error" in bad and "amount" in bad.get("hint", ""))
    hits = desktools.search_docs("approval limit CFO", desktools.catalog())
    check("docs search finds the approval rule", hits and "50,000" in hits[0]["text"])

    desk_dir = tmp / "job"
    os.environ["SABHA_DESK"] = str(desk_dir)
    os.environ["SABHA_DESK_TASK"] = "t1"
    rc = desktools.main(["finding", "North leads", "--claim", "North sells 10187.5 in total", "--sql", "SELECT amout FROM sales"])
    check("finding refuses a failing query", rc == 1 and not (desk_dir / "findings.jsonl").exists())
    rc = desktools.main(["finding", "North leads sales", "--claim", "North sells 10,187.50, more than South at 5000",
                         "--sql", "SELECT region, round(sum(amount), 2) AS total FROM sales GROUP BY 1 ORDER BY 2 DESC"])
    rc2 = desktools.main(["finding", "Made up", "--claim", "East sells 99,999", "--sql", "SELECT region, sum(amount) FROM sales GROUP BY 1"])
    fs = [json.loads(x) for x in (desk_dir / "findings.jsonl").read_text().splitlines()]
    check("finding recorded with its real result", rc == 0 and rc2 == 0 and fs[0]["evidence"][0]["result"]["rows"][0][0] == "N")
    from sabha.desk import verify_finding
    v1, v2 = verify_finding(fs[0]), verify_finding(fs[1])
    check(f"verifier: honest finding verified ({v1['verdict']} {v1['score']})", v1["verdict"] == "verified")
    check(f"verifier: made-up number not verified ({v2['verdict']} {v2['score']})", v2["verdict"] != "verified" and "99,999" in v2["ungrounded"])
    # from the 4-hour run: ids are not amounts; honest percentages of the result count
    from sabha.desk import claim_numbers, grounded_derived
    check("CC-100 style ids are not numbers", [r for _, _, r in claim_numbers("25 cost centers (CC-100, CC-500) have 91% of errors")] == ["25", "91%"])
    check("a percent computed from the result is grounded", grounded_derived(91.0, True, [109.0, 120.0], "91%"))
    check("a made-up percent is not", not grounded_derived(37.0, True, [109.0, 120.0], "37%"))
    # signed by the tool with the job's key; a hand-written record (seen on the box: "rows": 25) is never verified
    from sabha.desk import clean_finding
    from sabha.desktools import sign
    os.environ["SABHA_DESK_KEY"] = "k" * 32
    desktools.main(["finding", "South sells 5000", "--claim", "South sells 5000.0", "--sql", "SELECT region, sum(amount) FROM sales WHERE region = 'S' GROUP BY 1"])
    rec = json.loads((desk_dir / "findings.jsonl").read_text().splitlines()[-1])
    check("tool signs with the job key", rec.get("sig") == sign("k" * 32, rec))
    forged = {"id": "Fforge", "task": "t1_analyze", "by": "hub", "headline": "25 violations", "claim": "25 invoices over 50,000",
              "evidence": [{"kind": "sql", "query": "SELECT region FROM sales", "result": {"columns": ["region"], "rows": 25, "total": 1}}]}
    cf = clean_finding(forged)
    check("malformed result is cleaned, not crashed on", cf["evidence"][0]["result"]["rows"] == [] and cf["evidence"][0]["result"].get("malformed"))
    vf = verify_finding(cf, signed=cf.get("sig") == sign("k" * 32, cf))
    check(f"hand-written record is not verified ({vf['verdict']})", vf["verdict"] == "unverified" and "hand-written" in vf["notes"][0])
    check("garbage records are dropped", clean_finding({"id": 3}) is None and clean_finding("x") is None)
    os.environ.pop("SABHA_DESK_KEY", None)
    # the data changes under the finding: no longer reproducible
    pl.DataFrame({"region": ["N"], "amount": [1.0]}).write_csv(tmp / "sales.csv")
    d.put_file(tmp / "sales.csv", push=False)
    wait(lambda: d.index["sales.csv"].get("status") == "ready" and d.index["sales.csv"]["tables"][0]["rows"] == 1, 60)
    v3 = verify_finding(fs[0])
    check(f"verifier: changed data breaks reproducibility ({v3['verdict']})", v3["reproducible"] is False and v3["verdict"] != "verified")
    for k in ("SABHA_DESK", "SABHA_DESK_TASK"):
        os.environ.pop(k, None)


def hub_api(tmp: Path) -> None:
    port = 8797
    data = tmp / "hubdata"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    env.pop("SABHA_DRIVE", None)
    proc = subprocess.Popen([sys.executable, "-m", "sabha", "--demo", "--no-auth", "--port", str(port), "--data", str(data)],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=open(tmp / "hub.log", "w"))
    base = f"http://127.0.0.1:{port}"

    def call(method, path, body=None, raw=None):
        data_ = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(base + path, method=method, data=data_,
                                     headers={"Content-Type": "application/octet-stream" if raw is not None else "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    try:
        check("hub up", bool(wait(lambda: _ok(base + "/api/state"), 40)))
        import polars as pl
        pl.DataFrame({"vendor": ["a", "b", "c", "a"] * 5000, "spend": [1.0, 2.0, 3.0, 4.0] * 5000}).write_csv(tmp / "spend.csv")
        blob = (tmp / "spend.csv").read_bytes()
        half = len(blob) // 2
        r1 = call("POST", f"/api/drive/upload?name=spend.csv&offset=0&total={len(blob)}", raw=blob[:half])
        r2 = call("POST", f"/api/drive/upload?name=spend.csv&offset={half}&total={len(blob)}", raw=blob[half:])
        check("chunked upload: two chunks make the file", not r1["done"] and r2["done"])
        ok = wait(lambda: any(f["name"] == "spend.csv" and f["status"] == "ready" for f in call("GET", "/api/drive")["files"]), 60)
        check("upload ingested", bool(ok))
        prev = call("GET", "/api/drive/table/spend?limit=3")
        check("table preview", prev.get("columns") == ["vendor", "spend"] and len(prev["rows"]) == 3)
        job = call("POST", "/api/desk/jobs", {"goal": "which vendor costs most", "hours": 0.1, "workers": 2})
        jid = job["id"]

        def has_verdicts():
            d = call("GET", f"/api/desk/jobs/{jid}")
            fs = d["findings"]
            return d if fs and any(f.get("by") == "mock" for f in fs) and all(f.get("check") for f in fs) and d["report"] else None
        d = wait(has_verdicts, 90, 2)
        check("desk job: findings with verdicts and a report", bool(d))
        if d:
            check("desk job: hub's duplicate scan found the repeated rows",
                  any(f.get("by") == "hub" and "duplicate" in f["headline"] for f in d["findings"]))
            ok = any(f.get("by") == "mock" and f["check"]["verdict"] == "verified" for f in d["findings"])
            check("desk job: demo worker finding verified", ok)
            if not ok:
                print(json.dumps([{k: f.get(k) for k in ("id", "by", "signed", "headline", "check")} for f in d["findings"]], indent=1)[:2500])
            check("desk job: tasks planned from the schema", len(d["tasks"]) >= 2)
        call("POST", f"/api/desk/jobs/{jid}/stop", {"how": "now"})
        st = wait(lambda: call("GET", f"/api/desk/jobs/{jid}")["job"]["status"] in ("stopped", "finished"), 60, 1)
        check("desk job stops", bool(st))
        rw = urllib.request.urlopen(base + "/api/desk/rewards", timeout=10).read().decode()
        check("rewards ledger has task scores", '"score"' in rw)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if fails:
            print((tmp / "hub.log").read_text()[-3000:])


def _ok(url):
    try:
        urllib.request.urlopen(url, timeout=2)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp(prefix="sabha-desk-"))
    try:
        unit()
        drive_and_tools(tmp)
        hub_api(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
    sys.exit(1 if fails else 0)
