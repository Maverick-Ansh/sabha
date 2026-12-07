"""`models`: the agents' command to find, add, test and use models. The hub checks every model before it can be used
(sabha/provision.py, PROTOCOL.md section 26).

  models                          the language models on the box, and every model agents added (with its test)
  models find WORDS [--kind tool|llm] [--task TASK]
                                  tool (default): small Hugging Face task models, most downloaded first
                                  llm: language models, each with whether it fits a GPU here
  models add OWNER/NAME [--kind tool|llm] [--task TASK] [--why TEXT] [--probe PROMPT --expect TEXT] [--no-wait]
                                  the hub downloads it and tests it; you see each step; it ends ready, failed or no room
  models status ID                one added model's record
  models test ID                  test a ready model again
  models run OWNER/NAME (--text T [--text T ...] | --sql "SELECT ..." --column COL | --file F --column COL | --image PATH ...)
             [--labels "a,b,c"] [--question Q] [--out out/result.csv] [--limit N]
                                  run a ready tool model; with --out every input row is written with the model's output
  models ask ROLE "prompt" [--max N] [--think]
                                  one answer from a language model on the box (deep, reader, or a role an agent added)
  models remove ID                remove a model an agent added (the owner's models cannot be removed here)

Also `python -m sabha.modeltools selftest OWNER/NAME --task TASK`: the hub's own one-sample test of a tool model.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SAMPLE_TEXTS = ["Revenue grew 12% year over year and operating margins improved.",
                "The company missed guidance, cut its dividend and announced layoffs."]
NER_TEXT = "Acme Corp paid Nimbus Cloud 1.2 million dollars in Berlin on 3 March 2025."
LABELS = ["travel", "software", "consulting"]


# ---------------------------------------------------------------- hub calls

def hub(method: str, path: str, body: dict | None = None, timeout: float = 60):
    base = os.environ.get("SABHA_HUB", "").rstrip("/")
    tok = os.environ.get("SABHA_AGENT_TOKEN", "")
    if not (base and tok) and os.environ.get("SABHA_DRIVE"):  # dsh drops *TOKEN* env names: the hub leaves a copy
        try:
            acc = json.loads((Path(os.environ["SABHA_DRIVE"]).parent / "agent_access.json").read_text("utf-8"))
            base, tok = base or acc.get("hub", "").rstrip("/"), tok or acc.get("token", "")
        except (OSError, ValueError):
            pass
    if not base or not tok:
        raise SystemExit("models: SABHA_HUB / SABHA_AGENT_TOKEN are not set (this command runs inside a Sabha mission)")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or str(e)
        except ValueError:
            msg = str(e)
        raise SystemExit(f"models: {msg}") from None
    except urllib.error.URLError as e:
        raise SystemExit(f"models: the hub did not answer ({e.reason})") from None


def show(rec: dict, steps: bool = False) -> None:
    tag = rec.get("role") or rec.get("task") or rec.get("kind") or ""
    print(f"{rec['id']}  {rec['status'].upper():8} {rec['kind'] or '?':4}  {rec['hf']}  ({tag})  by {rec.get('by')}")
    if rec.get("error"):
        print(f"    why: {rec['error']}")
    t = rec.get("test") or {}
    for p in t.get("probes") or []:
        print(f"    probe {'passed' if p['ok'] else 'FAILED'}: {p['prompt'][:70]!r} -> {(p.get('answer') or p.get('error') or '')[:90]!r}"
              + (f"  ({p['tok_s']} tok/s)" if p.get("tok_s") else ""))
    if t.get("output") is not None:
        print(f"    sample: {json.dumps(t['output'], ensure_ascii=False)[:200]}  ({t.get('device')}, load {t.get('load_s')} s)")
    if steps:
        for s in rec.get("steps") or []:
            print(f"    . {s['text']}")


# ---------------------------------------------------------------- commands

def cmd_list(_a) -> int:
    d = hub("GET", "/api/provision")
    print("Language models on the box:")
    for s in d.get("served") or []:
        print(f"  {s['role']:7} {s['status']:8} {s['label']}  (GPU {','.join(map(str, s.get('gpus') or []))})"
              + ("  [added by an agent]" if s.get("added_by_agent") else ""))
    recs = d.get("models") or []
    print(f"\nModels agents added ({len(recs)}):" if recs else "\nNo model added by agents yet. `models find WORDS` to look for one.")
    for r in recs[:30]:
        show(r)
    return 0


def cmd_find(a) -> int:
    from urllib.parse import urlencode
    d = hub("GET", "/api/provision/find?" + urlencode({"q": " ".join(a.words), "kind": a.kind, "task": a.task or ""}), timeout=120)
    ms = d.get("models") or []
    if not ms:
        print("Nothing found. Try other words" + (" or another --task" if a.kind == "tool" else "") + ".")
        return 0
    for m in ms:
        if d["kind"] == "llm":
            print(f"  {m['hf']:50} {float(m.get('weights_gib') or 0):5.1f} GB  fits: {m['fits']:5}  {m.get('why', '')[:90]}")
        else:
            gib = f"{m['weights_gib']:.2f} GB" if m.get("weights_gib") else "size ?"
            print(f"  {m['hf']:55} {m['task']:26} {m['downloads']:>10,} downloads  {gib}")
    print("\nAdd one with: models add OWNER/NAME" + ("  --kind llm" if d["kind"] == "llm" else "  --why \"what it is for\""))
    return 0


def cmd_add(a) -> int:
    body = {"hf": a.hf, "kind": a.kind or "", "task": a.task or "", "why": a.why or "",
            "by": os.environ.get("SABHA_AGENT_NAME") or os.environ.get("SABHA_MISSION") or "agent",
            "mission": os.environ.get("SABHA_MISSION") or ""}
    if a.probe:
        body["probe"] = {"prompt": a.probe, "expect": a.expect or ""}
    rec = hub("POST", "/api/provision", body)
    print(f"{rec['id']}: {rec['hf']} asked for. The hub tests it before anyone can use it.")
    if a.no_wait:
        print(f"Check on it with: models status {rec['id']}")
        return 0
    seen, deadline = 0, time.time() + a.wait
    while True:
        steps = rec.get("steps") or []
        for s in steps[seen:]:
            print(f"  . {s['text']}", flush=True)
        seen = len(steps)
        if rec["status"] in ("ready", "failed", "no_room", "removed"):
            break
        if time.time() > deadline:
            print(f"Still {rec['status']} after {a.wait // 60} minutes. It carries on: models status {rec['id']}")
            return 0
        time.sleep(5)
        rec = hub("GET", f"/api/provision/{rec['id']}")
    print()
    show(rec)
    if rec["status"] == "ready":
        if rec["kind"] == "llm":
            print(f"Use it: models ask {rec['role']} \"your prompt\"")
        else:
            print(f"Use it: models run {rec['hf']} --sql \"SELECT ... FROM table\" --column COL --out out/{rec['hf'].split('/')[-1]}.csv")
        return 0
    return 1


def cmd_status(a) -> int:
    show(hub("GET", f"/api/provision/{a.id}"), steps=True)
    return 0


def cmd_test(a) -> int:
    show(hub("POST", f"/api/provision/{a.id}/test", {}, timeout=400), steps=False)
    return 0


def cmd_remove(a) -> int:
    show(hub("DELETE", f"/api/provision/{a.id}"))
    return 0


def cmd_ask(a) -> int:
    prompt = a.prompt if a.prompt != "-" else sys.stdin.read()
    d = hub("POST", "/api/provision/ask", {"model": a.role, "prompt": prompt, "max_tokens": a.max, "think": a.think}, timeout=620)
    print(d.get("text", ""))
    print(f"\n({d.get('model')}, {d.get('seconds')} s)", file=sys.stderr)
    return 0


# ---------------------------------------------------------------- running a tool model

def _device():
    import torch
    if not torch.cuda.is_available():
        return -1, "cpu"
    best, free_best = -1, 0
    for i in range(torch.cuda.device_count()):
        free, _ = torch.cuda.mem_get_info(i)
        if free > free_best:
            best, free_best = i, free
    if free_best < 1.5 * 2 ** 30:  # the language models hold the GPUs: a small model runs fine on the CPU
        return -1, "cpu"
    return best, f"cuda:{best}"


def _pipeline(hf: str, task: str):
    from transformers import pipeline
    dev, name = _device()
    kw = {"aggregation_strategy": "simple"} if task == "token-classification" else {}
    if task in ("feature-extraction", "sentence-similarity"):
        try:
            from sentence_transformers import SentenceTransformer
            m = SentenceTransformer(hf, device=name if dev >= 0 else "cpu")
            return ("st", m), name
        except Exception:  # noqa: BLE001 (not a sentence-transformers repo: plain feature extraction)
            task = "feature-extraction"
    return ("hf", pipeline(task, model=hf, device=dev, **kw)), name


def _sample_image():
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (384, 96), "white")
    ImageDraw.Draw(im).text((12, 36), "INVOICE 1234   TOTAL 560.00", fill="black")
    return im


def _jsonable(x):
    try:
        import numpy as np
        if isinstance(x, np.generic):
            return x.item()
        if isinstance(x, np.ndarray):
            return x.tolist()
    except ImportError:
        pass
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


def apply(pipe, task: str, inputs: list, labels: list[str] | None = None, question: str = "", batch: int = 16) -> list:
    """One output per input, in a shape that fits a table cell."""
    kind, p = pipe
    if kind == "st":
        emb = p.encode(inputs, batch_size=batch, normalize_embeddings=True, show_progress_bar=False)
        return [list(map(float, v)) for v in emb]
    if task == "zero-shot-classification":
        res = p(inputs, candidate_labels=labels or LABELS, batch_size=batch)
        res = res if isinstance(res, list) else [res]
        return [{"label": r["labels"][0], "score": round(float(r["scores"][0]), 4)} for r in res]
    if task in ("question-answering",):
        return [_jsonable(p(question=question or "What is this about?", context=t)) for t in inputs]
    if task == "fill-mask":
        mask = p.tokenizer.mask_token
        return [[{"token": r["token_str"], "score": round(float(r["score"]), 4)} for r in p(t.replace("[MASK]", mask))[:3]] for t in inputs]
    if task == "feature-extraction":
        out = []
        for t in inputs:
            v = p(t, truncation=True)
            import numpy as np
            a = np.asarray(v, dtype="float32").reshape(-1, np.asarray(v).shape[-1]).mean(0)
            out.append([float(x) for x in a / (np.linalg.norm(a) or 1)])
        return out
    kw = {"truncation": True} if task in ("text-classification", "summarization", "translation", "text2text-generation") else {}
    if task in ("summarization", "text2text-generation", "translation"):
        kw["max_length"] = 160
    res = p(inputs, batch_size=batch, **kw)
    res = res if isinstance(res, list) else [res]
    out = []
    for r in res:
        r = _jsonable(r)
        if task == "text-classification":
            r = r[0] if isinstance(r, list) else r
            out.append({"label": r.get("label"), "score": round(float(r.get("score", 0)), 4)})
        elif isinstance(r, list) and r and isinstance(r[0], dict) and "generated_text" in r[0]:
            out.append(r[0]["generated_text"])
        elif isinstance(r, dict) and ("summary_text" in r or "translation_text" in r or "generated_text" in r):
            out.append(r.get("summary_text") or r.get("translation_text") or r.get("generated_text"))
        else:
            out.append(r)
    return out


def cmd_selftest(a) -> int:
    """The hub runs this in its own process: load the model, run it once on a sample, print one JSON line."""
    res = {"ok": False, "hf": a.hf, "task": a.task}
    try:
        t0 = time.time()
        pipe, dev = _pipeline(a.hf, a.task)
        res.update(load_s=round(time.time() - t0, 1), device=dev)
        t1 = time.time()
        if a.task in ("image-to-text", "image-classification", "object-detection"):
            out = _jsonable(pipe[1](_sample_image()))
        elif a.task == "document-question-answering":
            out = _jsonable(pipe[1](image=_sample_image(), question="What is the total?"))
        elif a.task == "automatic-speech-recognition":
            import numpy as np
            out = _jsonable(pipe[1]({"raw": np.zeros(16000, dtype="float32"), "sampling_rate": 16000}))
        elif a.task == "table-question-answering":
            out = _jsonable(pipe[1](table={"vendor": ["Nimbus", "Acme"], "amount": ["300", "120"]}, query="Which vendor has the larger amount?"))
        elif a.task == "token-classification":
            out = apply(pipe, a.task, [NER_TEXT])[0]
        elif a.task == "fill-mask":
            out = apply(pipe, a.task, ["The company reported a [MASK] quarter."])[0]
        else:
            out = apply(pipe, a.task, SAMPLE_TEXTS, labels=LABELS, question="What happened to margins?")
            if out and isinstance(out[0], list) and out[0] and isinstance(out[0][0], float):  # embeddings: show the size, not 768 numbers
                import math
                cos = sum(x * y for x, y in zip(out[0], out[1])) / (math.sqrt(sum(x * x for x in out[0])) * math.sqrt(sum(y * y for y in out[1])) or 1)
                out = {"dims": len(out[0]), "cosine_of_the_two_samples": round(cos, 4)}
        res.update(run_s=round(time.time() - t1, 2), output=out, ok=out not in (None, "", [], {}))
        if not res["ok"]:
            res["error"] = "the model gave an empty output on the sample"
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    print(json.dumps(res, ensure_ascii=False, default=str))
    return 0 if res["ok"] else 1


def _read_rows(a) -> tuple[list[dict], list]:
    """(rows, inputs) from --text, --image, --sql or --file."""
    if a.text:
        return [{"text": t} for t in a.text], list(a.text)
    if a.image:
        from PIL import Image
        return [{"image": p} for p in a.image], [Image.open(p).convert("RGB") for p in a.image]
    if not a.column:
        raise SystemExit("models run: say which column holds the input: --column COL")
    if a.sql:
        from .desktools import connect
        con = connect()
        cur = con.execute(f"SELECT * FROM ({a.sql}) AS q LIMIT {int(a.limit)}")
    elif a.file:
        import duckdb
        con = duckdb.connect()
        cur = con.execute("SELECT * FROM read_csv_auto(?) LIMIT ?" if a.file.lower().endswith((".csv", ".tsv")) else
                          "SELECT * FROM read_parquet(?) LIMIT ?", [a.file, int(a.limit)])
    else:
        raise SystemExit("models run: give the input with --text, --image, --sql with --column, or --file with --column")
    cols = [d[0] for d in cur.description]
    if a.column not in cols:
        raise SystemExit(f"models run: no column {a.column!r}; the columns are: {', '.join(cols)}")
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return rows, ["" if r[a.column] is None else str(r[a.column])[:4000] for r in rows]


def cmd_run(a) -> int:
    d = hub("GET", "/api/provision")
    rec = next((r for r in d.get("models") or [] if r.get("hf") == a.hf and r.get("kind") == "tool" and r.get("status") == "ready"), None)
    if rec is None:
        raise SystemExit(f"models run: {a.hf} is not a ready tool model. Add it first (the hub tests it): models add {a.hf}")
    rows, inputs = _read_rows(a)
    if not inputs:
        print("No input rows.")
        return 0
    t0 = time.time()
    pipe, dev = _pipeline(a.hf, rec["task"])
    labels = [x.strip() for x in a.labels.split(",")] if a.labels else None
    outs = []
    for i in range(0, len(inputs), 256):
        outs.extend(apply(pipe, rec["task"], inputs[i:i + 256], labels=labels, question=a.question or ""))
        if len(inputs) > 256:
            print(f"  {min(i + 256, len(inputs)):,}/{len(inputs):,}", file=sys.stderr, flush=True)
    secs = round(time.time() - t0, 1)
    for r, o in zip(rows, outs):
        if isinstance(o, dict) and set(o) <= {"label", "score"}:
            r["model_label"], r["model_score"] = o.get("label"), o.get("score")
        elif isinstance(o, list) and o and isinstance(o[0], float):
            r["embedding"] = o
        else:
            r["model_output"] = o if isinstance(o, str) else json.dumps(_jsonable(o), ensure_ascii=False, default=str)
    if a.out:
        import pandas as pd
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        df = pd.DataFrame(rows)
        if out.suffix == ".parquet" or "embedding" in df.columns:
            out = out.with_suffix(".parquet")
            df.to_parquet(out, index=False)
        else:
            df.to_csv(out, index=False)
        print(f"wrote {out} ({len(df):,} rows; {secs} s on {dev})")
    labels_seen = [r.get("model_label") for r in rows if r.get("model_label") is not None]
    if labels_seen:
        from collections import Counter
        print("labels: " + ", ".join(f"{k} {v:,}" for k, v in Counter(labels_seen).most_common(8)))
    for r in rows[:8]:
        show_r = {k: v for k, v in r.items() if k != "embedding"}
        print("  " + json.dumps(show_r, ensure_ascii=False, default=str)[:240])
    if not a.out and len(rows) > 8:
        print(f"  ... {len(rows) - 8:,} more: add --out out/NAME.csv to keep them all")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="models", description="Find, add, test and use models (the hub tests each one).")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    f = sub.add_parser("find")
    f.add_argument("words", nargs="+")
    f.add_argument("--kind", choices=("tool", "llm"), default="tool")
    f.add_argument("--task", default="")
    ad = sub.add_parser("add")
    ad.add_argument("hf")
    ad.add_argument("--kind", choices=("tool", "llm"), default="")
    ad.add_argument("--task", default="")
    ad.add_argument("--why", default="")
    ad.add_argument("--probe", default="")
    ad.add_argument("--expect", default="")
    ad.add_argument("--no-wait", action="store_true")
    ad.add_argument("--wait", type=int, default=2400)
    for name in ("status", "test", "remove"):
        sub.add_parser(name).add_argument("id")
    r = sub.add_parser("run")
    r.add_argument("hf")
    r.add_argument("--text", action="append")
    r.add_argument("--image", action="append")
    r.add_argument("--sql", default="")
    r.add_argument("--file", default="")
    r.add_argument("--column", default="")
    r.add_argument("--labels", default="")
    r.add_argument("--question", default="")
    r.add_argument("--out", default="")
    r.add_argument("--limit", type=int, default=20000)
    k = sub.add_parser("ask")
    k.add_argument("role")
    k.add_argument("prompt")
    k.add_argument("--max", type=int, default=800)
    k.add_argument("--think", action="store_true")
    st = sub.add_parser("selftest")
    st.add_argument("hf")
    st.add_argument("--task", required=True)
    a = ap.parse_args(argv)
    fn = {None: cmd_list, "list": cmd_list, "find": cmd_find, "add": cmd_add, "status": cmd_status, "test": cmd_test,
          "remove": cmd_remove, "run": cmd_run, "ask": cmd_ask, "selftest": cmd_selftest}[a.cmd]
    return fn(a)


if __name__ == "__main__":
    sys.exit(main())
