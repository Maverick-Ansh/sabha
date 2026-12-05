"""Build the dashboard's data files from ../results.json.

tasks.json       one row per task: the specialist's best run WITH worked examples (v2 or v2b),
                 the 9B generalist (v2, same 5 examples few-shot), Qwen4-35B-A3B (same examples).
runs.json        one row per task per run (v1, v2, v2b), to see how each fix moved the result.
qwen4serve.json  how Qwen4-35B-A3B was served on the two T4s (measured on the box, Cells 14 and 16).
"""
import json
import os
import sys
from decimal import ROUND_HALF_UP, Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "results.json")
FRACTION = {"entity F1", "accuracy", "exact answer", "pass@1"}


def half_up(v, places):
    return float(Decimal(str(v)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def score(v, metric):
    if v is None:
        return None
    if metric in FRACTION:
        return half_up(v, 3)
    if metric in ("WER", "CER"):
        return half_up(v, 2)
    return half_up(v, 1)  # chrF, ROUGE-L


def secs(v):
    return None if v is None else float(f"{v:.3g}")


def better(a, b, hb):
    """True when score a beats score b (None never wins)."""
    if a is None:
        return False
    if b is None:
        return True
    return a > b if hb else a < b


def main():
    runs = json.load(open(SRC, encoding="utf-8"))["runs"]
    by = {name: {t["task"]: t for t in r["tasks"]} for name, r in runs.items() if name != "qwen4"}
    q4 = {t["task"]: t for t in runs["qwen4"]["tasks"]}

    tasks = []
    for task, v2 in by["v2"].items():
        best, run = v2, "v2"
        v2b = by["v2b"].get(task)
        if v2b and better(v2b["spec"], v2["spec"], v2["hb"]):
            best, run = v2b, "v2b"
        m, q = v2["metric"], q4.get(task, {})
        tasks.append({
            "task": task, "title": v2["title"], "metric": m, "higher_better": v2["hb"], "n": v2["n"],
            "specialist": score(best["spec"], m), "spec_run": run, "hired": best["hired"], "engine": best["engine"],
            "gen9b": score(v2["gen"], m), "qwen4": score(q.get("q4"), m),
            "spec_s": secs(best["spec_s"]), "gen9b_s": secs(v2.get("gen_s")), "qwen4_s": secs(q.get("q4_s")),
        })

    rows = []
    for name in ("v1", "v2", "v2b"):
        for task, t in by[name].items():
            m = t["metric"]
            gen_s = t.get("gen_s") if t.get("gen_s") is not None else by["v2"][task].get("gen_s") if name == "v2b" else None
            rows.append({
                "run": name, "task": task, "title": t["title"], "hired": t["hired"],
                "specialist": score(t["spec"], m), "gen9b": score(t.get("gen"), m), "metric": m,
                "spec_s": secs(t["spec_s"]), "gen9b_s": secs(gen_s), "job_min": round(t["total_s"] / 60, 1),
                "searches": t["searches"], "models_seen": t["models_seen"], "models_fit": t["models_fit"],
            })

    # Measured on the Kaggle box: llama-server log (memory) and Cell 16 (speed), 2026-12-05.
    serve = [
        {"measure": "decode_1", "label": "Decode, one stream", "value": 29.8, "unit": "tok/s"},
        {"measure": "decode_4", "label": "Decode, four streams together", "value": 48.6, "unit": "tok/s"},
        {"measure": "decode_4_each", "label": "Decode per stream, four at once", "value": 13.5, "unit": "tok/s"},
        {"measure": "gpu0", "label": "GPU 0 memory used", "value": 12.2, "unit": "GB of 15.4"},
        {"measure": "gpu1", "label": "GPU 1 memory used", "value": 13.0, "unit": "GB of 15.4"},
        {"measure": "ple_cpu", "label": "Per-layer embedding table kept in CPU RAM", "value": 10.7, "unit": "GB"},
        {"measure": "gguf", "label": "Model file, UD-Q4_K_XL", "value": 36.2, "unit": "GB"},
        {"measure": "load", "label": "Load time", "value": 2.5, "unit": "min"},
        {"measure": "ctx", "label": "Context per slot (4 slots)", "value": 16384, "unit": "tokens"},
    ]

    code = open(os.path.abspath(__file__), encoding="utf-8").read()
    meta = [{"label": "make_data.py", "value": code, "type": "code", "lang": "python"},
            {"label": "Input", "value": "docs/bench/2026-12-05/results.json in the Sabha repo, branch feat/specialists"}]
    for name, data in (("tasks", tasks), ("runs", rows), ("qwen4serve", serve)):
        with open(os.path.join(HERE, f"{name}.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"rows": data, "meta": meta}, f, ensure_ascii=False, indent=1)
        print(name, len(data), "rows")


if __name__ == "__main__":
    sys.exit(main())
