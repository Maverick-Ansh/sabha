"""Study (sabha/study.py): paragraphs, the quote locator, and the four guides end to end on a demo hub.

Run: python tests/test_study.py            (starts its own demo hub on a free port, mock models)
     python tests/test_study.py --hub URL --token T --arxiv 1706.03762   (against a real box, real models)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sabha.study import Locator, first_number, has_number, paragraphs  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


PAPER = """## 1 Introduction

Large language models read long documents slowly. We propose Skim, a reader that skips text it does not need.

On the LongBench suite Skim reaches 61.4% accuracy, compared with 58.2% for the full reader, while reading 3.1x fewer tokens.

## 2 Method

### 2.1 Gates

Each block of 64 tokens gets a gate score from a small network. Blocks with a score under 0.3 are skipped and never enter the attention layers.

We train the gate with a budget loss so that about half of the blocks are skipped on average.

## 3 Results

| Model | Accuracy | Tokens |
| Full | 58.2 | 100% |
| Skim | 61.4 | 32% |

Skim runs 2.4 times faster than the full reader on an A100 GPU at the same batch size of 8.

## 4 Limitations

The gate is trained on English text only, so we do not know how it behaves on code or on other languages.
"""


def unit() -> None:
    sections = [{"title": t.split("\n", 1)[0].strip(), "text": t.split("\n", 1)[1].strip()} for t in re.split(r"(?m)^## ", PAPER)[1:]]
    paras, secs = paragraphs(sections)
    kinds = [p["kind"] for p in paras]
    check("paragraphs: sections kept", len(secs) == 4, str(secs))
    check("paragraphs: sub-heading found", any(p["kind"] == "h" and "Gates" in p["text"] for p in paras), str(paras))
    check("paragraphs: numbered in order", [p["i"] for p in paras] == list(range(len(paras))))
    check("paragraphs: table kept as one block", any(p["text"].startswith("|") and "\n" in p["text"] for p in paras))
    check("paragraphs: mostly text", kinds.count("p") >= 6, str(kinds))
    loc = Locator(paras)
    at = loc.find("Blocks with a score under 0.3 are skipped and never enter the attention layers.")
    ok = bool(at) and paras[at["i"]]["text"][at["s"]:at["e"]].startswith("Blocks with a score")
    check("locator: exact quote", ok, str(at))
    at = loc.find("blocks   WITH a score under 0.3 are SKIPPED")
    check("locator: case and spaces do not matter", bool(at) and "0.3" in paras[at["i"]]["text"][at["s"]:at["e"]], str(at))
    at = loc.find("Skim is 2.4 times quicker than the full reader on A100", near_number="2.4")
    check("locator: paraphrase finds the right sentence", bool(at) and "2.4" in paras[at["i"]]["text"][at["s"]:at["e"]], str(at))
    check("locator: unrelated text finds nothing", loc.find("The weather in Paris was sunny all week long.") is None)
    at = loc.find("with a score under 0.3 are skipped and never enter the attention layers.")
    check("locator: a partial quote widens to the whole sentence", bool(at) and paras[at["i"]]["text"][at["s"]:at["e"]].startswith("Blocks with"), str(at))
    one = paragraphs([{"title": "T", "text": "Some text that is long enough to be a paragraph of the paper, it goes on.\n\n| Transformer (big)\n| 28.4\n| 41.8"}])[0]
    check("paragraphs: a cell-per-line table row becomes one line", any(p["text"] == "| Transformer (big) | 28.4 | 41.8" for p in one), str(one))
    check("first_number", first_number("61.4%") == "61.4" and first_number("1,000 tokens") == "1000" and first_number("none") == "")
    check("has_number: whole numbers only", not has_number("a BLEU score of 41.0", "1") and has_number("took $3.5$ days", "3.5")
          and has_number("1,000 steps", "1000") and not has_number("28.45", "28.4"))


def call(base: str, token: str, method: str, path: str, body=None, timeout=120):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def live(base: str, token: str, source: str, text: str, limit_s: int) -> None:
    st = call(base, token, "POST", "/api/studies", {"source": source, "text": text, "question": "Why is it faster?"})
    sid = st["id"]
    check("create: study id", sid.startswith("st_"), sid)
    t0 = time.time()
    while time.time() - t0 < limit_s:
        st = call(base, token, "GET", f"/api/studies/{sid}")
        if st["status"] == "failed" or (st["status"] == "ready" and all(g["state"] not in ("working", "waiting") for g in st["guides"].values())):
            break
        time.sleep(2)
    print(f"  guides finished in {time.time() - t0:.0f} s")
    check("paper ready", st["status"] == "ready", st.get("error", ""))
    for g in ("atlas", "vernier", "horizon"):
        gs = st["guides"][g]
        check(f"{g}: done", gs["state"] == "done", gs.get("error", ""))
        check(f"{g}: has stops", len(gs.get("tour") or []) >= 1, str(gs.get("tour"))[:200])
        print(f"  {g}: {len(gs.get('tour') or [])} stops, {sum(1 for s in gs.get('tour') or [] if s.get('at'))} highlighted")
    paper = call(base, token, "GET", f"/api/studies/{sid}/paper")
    paras = paper["paras"]
    for g in ("atlas", "vernier", "horizon"):
        bad = [s for s in st["guides"][g]["tour"] if s.get("at") and not (0 <= s["at"]["i"] < len(paras)
               and 0 <= s["at"]["s"] < s["at"]["e"] <= len(paras[s["at"]["i"]]["text"]))]
        check(f"{g}: every highlight lands inside the paper", not bad, str(bad)[:200])
    for s in st["guides"]["vernier"]["tour"]:
        if s.get("kind") == "value" and s.get("at"):
            span = paras[s["at"]["i"]]["text"][s["at"]["s"]:s["at"]["e"]].replace(",", "")
            check(f"vernier: {s['value']} is in its highlighted sentence", has_number(span, first_number(s["value"])), span[:120])
    first = next(p["i"] for p in paras if p["kind"] == "p")
    t1 = time.time()
    r = call(base, token, "POST", f"/api/studies/{sid}/explain", {"i": first}, timeout=300)
    check("lantern: explains a paragraph", len(r.get("text", "")) > 20, str(r)[:200])
    print(f"  lantern first paragraph {time.time() - t1:.1f} s")
    nxt = next(p["i"] for p in paras if p["kind"] == "p" and p["i"] > first)
    time.sleep(1 if "127.0.0.1" in base else 12)
    t1 = time.time()
    r2 = call(base, token, "POST", f"/api/studies/{sid}/explain", {"i": nxt}, timeout=300)
    print(f"  lantern next paragraph {time.time() - t1:.1f} s (prepared ahead)")
    check("lantern: next paragraph", len(r2.get("text", "")) > 20)
    a = call(base, token, "POST", f"/api/studies/{sid}/ask", {"guide": "atlas", "question": "What is the main idea?", "i": first}, timeout=300)
    check("ask: an answer", len(a.get("answer", "")) > 10, str(a)[:200])
    lst = call(base, token, "GET", "/api/studies")["studies"]
    check("list: study listed", any(s["id"] == sid for s in lst))
    if os.environ.get("KEEP_STUDY"):
        print("  kept study", sid)
        return
    call(base, token, "DELETE", f"/api/studies/{sid}")
    try:
        call(base, token, "GET", f"/api/studies/{sid}")
        check("delete: gone", False)
    except urllib.error.HTTPError as e:
        check("delete: gone", e.code == 404)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--arxiv", default="")
    ap.add_argument("--limit", type=int, default=900)
    a = ap.parse_args()
    unit()
    if a.hub:
        live(a.hub.rstrip("/"), a.token, a.arxiv, "" if a.arxiv else PAPER, a.limit)
    else:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        data = tempfile.mkdtemp(prefix="sabha-study-")
        hub = subprocess.Popen([sys.executable, "-m", "sabha", "--demo", "--no-auth", "--port", str(port), "--data", data],
                               cwd=os.path.join(os.path.dirname(__file__), ".."), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(60):
                try:
                    urllib.request.urlopen(base + "/api/studies", timeout=2)
                    break
                except Exception:
                    time.sleep(0.5)
            live(base, "", "", PAPER, 120)
        finally:
            hub.terminate()
            hub.wait(10)
    print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {', '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
