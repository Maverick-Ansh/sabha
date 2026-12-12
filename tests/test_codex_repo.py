"""Code Codex from GitHub: link parsing, file classes, code-proven links, and a repo job end to end.

Run: python tests/test_codex_repo.py                    (own demo hub, mock models; needs internet for the clone)
     python tests/test_codex_repo.py --hub URL --token T  (against a real box, real models)
Options: --repo karpathy/nanoGPT  --lines model.py  --map train.py,sample.py,configurator.py  --limit 1500
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sabha.codex_links import code_relations, file_links, merge  # noqa: E402
from sabha.codex_repo import classify, parse_github, suggest  # noqa: E402
from sabha.util import ApiError  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def _cell(index: int, path: str, lang: str, code: str, start: int) -> dict:
    lines = [{"n": start + i, "cell_line": i + 1, "text": t} for i, t in enumerate(code.split("\n"))]
    return {"index": index, "label": path, "path": path, "language": lang, "title": path, "lines": lines,
            "start_line": start, "end_line": start + len(lines) - 1, "output": ""}


def unit() -> None:
    p = parse_github("https://github.com/karpathy/nanoGPT")
    check("parse: plain link", (p["owner"], p["repo"], p["ref"], p["path"]) == ("karpathy", "nanoGPT", "", ""), str(p))
    p = parse_github("github.com/vllm-project/vllm.git")
    check("parse: .git, no scheme", (p["owner"], p["repo"]) == ("vllm-project", "vllm"), str(p))
    p = parse_github("https://github.com/a/b/tree/dev/src/core?tab=readme#top")
    check("parse: tree link with ref and folder", (p["ref"], p["path"], p["kind"]) == ("dev", "src/core", "tree"), str(p))
    p = parse_github("https://github.com/a/b/blob/main/x/y.py")
    check("parse: blob link", (p["ref"], p["path"], p["kind"]) == ("main", "x/y.py", "blob"), str(p))
    check("parse: owner/repo shorthand", parse_github("karpathy/nanoGPT")["repo"] == "nanoGPT")
    try:
        parse_github("not a link at all")
        check("parse: rejects junk", False)
    except ApiError:
        check("parse: rejects junk", True)

    kinds = {f: classify(f, 2000)["kind"] for f in
             ["src/app.py", "tests/test_app.py", "node_modules/x/index.js", "logo.png", "README.md", "pyproject.toml",
              "web/js/main.js", "nb/demo.ipynb", "dist/bundle.min.js", "Makefile", "pkg/foo_test.go"]}
    want = {"src/app.py": "source", "tests/test_app.py": "test", "node_modules/x/index.js": "vendor", "logo.png": "binary",
            "README.md": "docs", "pyproject.toml": "config", "web/js/main.js": "source", "nb/demo.ipynb": "notebook",
            "dist/bundle.min.js": "vendor", "Makefile": "source", "pkg/foo_test.go": "test"}
    check("classify: kinds", kinds == want, str({k: v for k, v in kinds.items() if want[k] != v}))
    check("classify: too big cannot be picked", not classify("big.py", 900_000)["ok"])
    files = [classify(f, s) for f, s in [("main.py", 9000), ("a/b/c/deep.py", 9000), ("tests/test_x.py", 9000),
                                         ("vendor/lib.py", 9000), ("tiny.py", 50), ("README.md", 3000)]]
    sug = suggest(files)
    check("suggest: source in, tests/vendor/tiny/docs out", "main.py" in sug and not {"tests/test_x.py", "vendor/lib.py",
          "tiny.py", "README.md"} & set(sug), str(sug))

    py_a = "import os\nMAX_LEN = 512\n\ndef load_model(path):\n    return open(path)\n\nclass Trainer:\n    pass"
    py_b = "from .model import load_model, MAX_LEN\n\ndef main():\n    m = load_model('x')  # load_model in a comment\n    t = Trainer()\n    print(MAX_LEN)\n"
    js_c = "export function renderPage(el) {\n  el.innerHTML = '';\n}\n"
    js_d = "import { renderPage } from './ui.js';\nrenderPage(document.body);\nconst s = 'renderPage(not real)';\n"
    cells = [_cell(0, "pkg/model.py", "python", py_a, 1), _cell(1, "pkg/train.py", "python", py_b, 20),
             _cell(2, "web/ui.js", "javascript", js_c, 40), _cell(3, "web/main.js", "javascript", js_d, 50)]
    blocks = [{"id": f"B0{i + 1}", "cell_index": i, "cell_label": c["label"], "start_line": c["start_line"],
               "end_line": c["end_line"], "title": c["label"]} for i, c in enumerate(cells)]
    art = {"blocks": blocks, "doc": {"cells": cells, "repo": {"files": [{"path": c["path"]} for c in cells]}}}
    rels = code_relations(art)
    got = {(r["from"], r["to"], r["kind"]) for r in rels}
    check("links: a call is 'invokes', caller to callee", ("B02", "B01", "invokes") in got, str(got))
    check("links: a constant is 'configures', definer to reader", ("B01", "B02", "configures") in got, str(got))
    check("links: across JS files too", ("B04", "B03", "invokes") in got, str(got))
    check("links: every code link is marked src=code", all(r["src"] == "code" for r in rels))
    check("links: nothing invented", got <= {("B02", "B01", "invokes"), ("B01", "B02", "configures"), ("B04", "B03", "invokes")}, str(got))
    inv = next(r for r in rels if r["kind"] == "invokes" and r["from"] == "B02")
    check("links: why names the call", "load_model()" in inv["why"] and "Trainer()" in inv["why"], inv["why"])
    m = merge([{"from": "B02", "to": "B01", "kind": "feeds", "why": "gets the model"},
               {"from": "B03", "to": "B04", "kind": "feeds", "why": "the model says it, the code calls the other way"},
               {"from": "B01", "to": "B03", "kind": "feeds", "why": "model only"}], rels)
    srcs = {(r["from"], r["to"]): r["src"] for r in m}
    check("merge: model+code pair becomes 'both'", srcs.get(("B02", "B01")) == "both", str(srcs))
    check("merge: a reverse-direction code link confirms the model", srcs.get(("B03", "B04")) == "both", str(srcs))
    check("merge: model-only stays 'model'", srcs.get(("B01", "B03")) == "model", str(srcs))
    check("merge: a second code link on the same pair is kept", srcs.get(("B01", "B02")) == "code", str(srcs))
    check("merge: nothing lost", len(m) == 4, str([(r["from"], r["to"], r["src"]) for r in m]))
    fl = {(x["from"], x["to"]) for x in file_links(art["doc"])}
    check("imports: python relative import", ("pkg/train.py", "pkg/model.py") in fl, str(fl))
    check("imports: js relative import", ("web/main.js", "web/ui.js") in fl, str(fl))


def call(base: str, token: str, method: str, path: str, body=None, timeout=300):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> {e.code}: {e.read()[:300]!r}") from None


def live(base: str, token: str, repo: str, lines: list[str], maps: list[str], limit_s: int, seats: dict) -> None:
    t0 = time.time()
    sc = call(base, token, "POST", "/api/codex/repo/scan", {"url": repo})
    print(f"  scan {sc['owner']}/{sc['repo']} via {sc.get('method')}: {len(sc['files'])} files in {time.time() - t0:.1f} s, "
          f"suggested {len(sc['suggested'])}")
    paths = {f["path"] for f in sc["files"]}
    check("scan: lists the repo", len(sc["files"]) > 3 and sc["sha"], str(sc)[:200])
    check("scan: picked files exist", set(lines + maps) <= paths, str(set(lines + maps) - paths))
    check("scan: suggests something", len(sc["suggested"]) >= 1)
    t1 = time.time()
    again = call(base, token, "POST", "/api/codex/repo/scan", {"url": repo})
    check("scan: second open is cached", again["id"] == sc["id"] and time.time() - t1 < 3)
    try:
        call(base, token, "POST", "/api/codex/repo/scan", {"url": "https://github.com/this-owner-does-not-exist-9x/nope-repo"})
        check("scan: a missing repo is a plain error", False)
    except RuntimeError as e:
        check("scan: a missing repo is a plain error", "400" in str(e) and "not find" in str(e).lower(), str(e)[:200])
    picks = [{"path": p, "mode": "lines"} for p in lines] + [{"path": p, "mode": "map"} for p in maps]
    job = call(base, token, "POST", "/api/codex", {"repo": {"scan_id": sc["id"], "files": picks}, "seats": seats})
    cid = job["id"]
    check("create: job from repo", cid.startswith("cx_") and job["source_type"] == "repo", str(job)[:200])
    t2 = time.time()
    while time.time() - t2 < limit_s:
        art = call(base, token, "GET", f"/api/codex/{cid}")
        if art["status"] in ("done", "failed"):
            break
        time.sleep(3)
    took = time.time() - t2
    a1, a2 = art["agents"]["line_explainer"], art["agents"]["architect"]
    print(f"  job {art['status']} in {took:.0f} s | lines {a1['done']}/{a1['total']} | blocks {len(art['blocks'])} | "
          f"systems {len(art['multiblocks'])} | relations {len(art['relations'])}")
    print(f"  models used: explainer {a1.get('used')} | architect {a2.get('used')}")
    check("job: done", art["status"] == "done", art.get("error") or art.get("note"))
    doc = art["doc"]
    explain_cells = {c["index"] for c in doc["cells"] if c.get("explain")}
    lex = art["line_explanations"]
    want_lines = {str(ln["n"]) for c in doc["cells"] if c["index"] in explain_cells for ln in c["lines"] if ln["text"].strip()}
    other_lines = {str(ln["n"]) for c in doc["cells"] if c["index"] not in explain_cells for ln in c["lines"] if ln["text"].strip()}
    check("lines: every line-by-line line explained", want_lines <= set(lex), f"{len(want_lines - set(lex))} missing")
    check("lines: overview-only files not explained", not (other_lines & set(lex)), f"{len(other_lines & set(lex))} extra")
    ids = [b["id"] for b in art["blocks"]]
    check("blocks: unique ids", len(ids) == len(set(ids)))
    check("blocks: ids in reading order", [b["start_line"] for b in art["blocks"]] == sorted(b["start_line"] for b in art["blocks"]))
    cell_of = {c["index"]: c for c in doc["cells"]}
    bad = [b["id"] for b in art["blocks"] if not (cell_of[b["cell_index"]]["start_line"] <= b["start_line"] <= b["end_line"] <= cell_of[b["cell_index"]]["end_line"])]
    check("blocks: every span inside its file", not bad, str(bad))
    covered = [bid for m in art["multiblocks"] for bid in m["block_ids"]]
    check("systems: every block in exactly one system", sorted(covered) == sorted(ids), f"{len(covered)} vs {len(ids)}")
    idset = set(ids)
    check("relations: endpoints are real blocks", all(r["from"] in idset and r["to"] in idset and r["from"] != r["to"] for r in art["relations"]))
    srcs = {r.get("src") for r in art["relations"]}
    check("relations: carry a source", srcs <= {"code", "model", "both"}, str(srcs))
    n_code = sum(1 for r in art["relations"] if r.get("src") in ("code", "both"))
    print(f"  relations seen in the code: {n_code} of {len(art['relations'])}; file imports: {len(art.get('file_links') or [])}")
    check("relations: some are proven by the code", n_code >= 1)
    for q in ("which part controls the GPU?", "where is the model defined?"):
        t3 = time.time()
        f = call(base, token, "POST", f"/api/codex/{cid}/find", {"q": q})
        print(f"  find {q!r} via {f['via']} in {time.time() - t3:.1f} s -> {[h['id'] + ' ' + h['title'] for h in f['hits'][:4]]}")
        if f.get("answer"):
            print(f"    answer: {f['answer'][:200]}")
        check(f"find: hits for {q!r}", len(f["hits"]) >= 1 and all(h["id"] in idset for h in f["hits"]), str(f)[:200])
    if maps:
        target = next(c["index"] for c in doc["cells"] if not c.get("explain"))
        call(base, token, "POST", f"/api/codex/{cid}/explain", {"cells": [target]})
        t4 = time.time()
        while time.time() - t4 < limit_s:
            art = call(base, token, "GET", f"/api/codex/{cid}")
            need = {str(ln["n"]) for ln in cell_of[target]["lines"] if ln["text"].strip()}
            if need <= set(art["line_explanations"]):
                break
            time.sleep(3)
        check("explain on demand: an overview file gets its lines", need <= set(art["line_explanations"]),
              f"{len(need - set(art['line_explanations']))} missing")
        print(f"  explained {len(need)} more lines on demand in {time.time() - t4:.0f} s")
    html_ok = urllib.request.urlopen(urllib.request.Request(base + f"/api/codex/{cid}/artifact.html",
                                     headers={"Authorization": f"Bearer {token}"} if token else {}), timeout=60).status == 200
    check("artifact: portable HTML renders", html_ok)
    if os.environ.get("KEEP_CODEX"):
        print("  kept job", cid)
        return
    call(base, token, "DELETE", f"/api/codex/{cid}")


def seats_matrix(base: str, token: str, repo: str, limit_s: int) -> None:
    """Every pinned seat pair on a small job: a pinned agent's calls all land on its own seat, and the job finishes.
    Run on a box with both seats loaded (the dual preset)."""
    sc = call(base, token, "POST", "/api/codex/repo/scan", {"url": repo})
    lines, maps = "configurator.py", "sample.py"
    picks = [{"path": lines, "mode": "lines"}, {"path": maps, "mode": "map"}]
    jobs = {}
    for ex, ar in (("deep", "reader"), ("reader", "deep"), ("deep", "deep"), ("reader", "reader")):
        job = call(base, token, "POST", "/api/codex", {"repo": {"scan_id": sc["id"], "files": picks},
                                                         "seats": {"line_explainer": ex, "architect": ar}})
        jobs[job["id"]] = (ex, ar)
    t0 = time.time()
    left = set(jobs)
    arts = {}
    while left and time.time() - t0 < limit_s:
        for cid in list(left):
            art = call(base, token, "GET", f"/api/codex/{cid}")
            if art["status"] in ("done", "failed"):
                arts[cid] = art
                left.discard(cid)
        time.sleep(3)
    print(f"  4 pinned jobs at once in {time.time() - t0:.0f} s")
    for cid, (ex, ar) in jobs.items():
        art = arts.get(cid) or call(base, token, "GET", f"/api/codex/{cid}")
        u1 = art["agents"]["line_explainer"].get("used") or {}
        u2 = art["agents"]["architect"].get("used") or {}
        tag = f"seats explainer={ex} architect={ar}"
        print(f"  {tag}: {art['status']} | explainer {u1} | architect {u2} | blocks {len(art['blocks'])} systems {len(art['multiblocks'])}")
        check(f"{tag}: done", art["status"] == "done", art.get("error") or art.get("note"))
        check(f"{tag}: explainer stayed on {ex}", set(u1) <= {ex} and u1.get(ex, 0) > 0, str(u1))
        check(f"{tag}: architect stayed on {ar}", set(u2) <= {ar} and u2.get(ar, 0) > 0, str(u2))
        if not os.environ.get("KEEP_CODEX"):
            call(base, token, "DELETE", f"/api/codex/{cid}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--repo", default="karpathy/nanoGPT")
    ap.add_argument("--lines", default="model.py")
    ap.add_argument("--map", default="train.py,sample.py,configurator.py")
    ap.add_argument("--limit", type=int, default=1500)
    ap.add_argument("--explainer", default="auto")
    ap.add_argument("--architect", default="auto")
    ap.add_argument("--unit-only", action="store_true")
    ap.add_argument("--seats", action="store_true", help="with --hub: run every pinned seat pair on a small job")
    a = ap.parse_args()
    unit()
    lines = [x for x in a.lines.split(",") if x]
    maps = [x for x in a.map.split(",") if x]
    seats = {"line_explainer": a.explainer, "architect": a.architect}
    if a.unit_only:
        pass
    elif a.hub and a.seats:
        seats_matrix(a.hub.rstrip("/"), a.token, a.repo, a.limit)
    elif a.hub:
        live(a.hub.rstrip("/"), a.token, a.repo, lines, maps, a.limit, seats)
    else:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        data = tempfile.mkdtemp(prefix="sabha-codex-")
        hub = subprocess.Popen([sys.executable, "-m", "sabha", "--demo", "--no-auth", "--port", str(port), "--data", data],
                               cwd=os.path.join(os.path.dirname(__file__), ".."), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(60):
                try:
                    urllib.request.urlopen(base + "/api/codex", timeout=2)
                    break
                except Exception:
                    time.sleep(0.5)
            live(base, "", a.repo, lines, maps, 300, seats)
        finally:
            hub.terminate()
            hub.wait(10)
    print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {', '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
