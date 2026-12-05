"""Specialists bench: does hiring a specialist beat asking the generalist?

Ten tasks with real benchmark data and a grader in code. For each task:
  specialist  the orchestrator (the deep model) runs a whole Specialists job (sabha/specialists.py): it is told
              only what the owner would say, never the dataset's name; it searches Hugging Face, picks, briefs,
              tries, runs, reviews
  generalist  the deep model does the task itself, one prompt per input (no thinking), with the same answer parser
Both are scored by the same grader on the same inputs. Speed is seconds per input once loaded; the specialist's
search-and-hire overhead is reported separately.

    python -m sabha.spbench --tasks all --n 30 --brain http://127.0.0.1:8001/v1 --model deep --gpu 1

Results: <home>/bench/<stamp>/results.json and RESULTS.md (written after every task).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .specialists import Brain, Job, finalize, roster_add, _norm


def _hf_file(repo: str, path: str) -> str:
    from huggingface_hub import hf_hub_download
    return hf_hub_download(repo, path, repo_type="dataset")


def _parquet(repo: str, path: str):
    import pandas as pd
    return pd.read_parquet(_hf_file(repo, path))


SEED = [7]  # the test inputs use seed 7; the worked examples another seed (and never a test input)


def _pick(n_total: int, n: int, seed: int | None = None) -> list[int]:
    return sorted(random.Random(SEED[0] if seed is None else seed).sample(range(n_total), min(n, n_total)))


# ---------------------------------------------------------------- graders


def _lev(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


def g_accuracy(preds, items):
    ok = [p is not None and _norm(p) == _norm(x["truth"]) for p, x in zip(preds, items)]
    labs = sorted({x["truth"] for x in items})
    f1s = []
    for lab in labs:
        tp = sum(1 for p, x in zip(preds, items) if p == lab and x["truth"] == lab)
        fp = sum(1 for p, x in zip(preds, items) if p == lab and x["truth"] != lab)
        fn = sum(1 for p, x in zip(preds, items) if p != lab and x["truth"] == lab)
        f1s.append(2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 0)
    return {"metric": "accuracy", "value": round(sum(ok) / max(1, len(ok)), 4), "higher_better": True,
            "macro_f1": round(sum(f1s) / max(1, len(f1s)), 4), "unanswered": sum(1 for p in preds if p is None)}


def g_entity_f1(preds, items):
    tp = fp = fn = 0
    for p, x in zip(preds, items):
        gold = [(_norm(e["text"]), e["type"]) for e in x["truth"]]
        pred = [(_norm(e["text"]), e["type"]) for e in (p or []) if isinstance(e, dict)]
        g = list(gold)
        for e in pred:
            if e in g:
                tp += 1
                g.remove(e)
            else:
                fp += 1
        fn += len(g)
    prec, rec = tp / max(1, tp + fp), tp / max(1, tp + fn)
    return {"metric": "entity F1", "value": round(2 * prec * rec / max(1e-9, prec + rec), 4), "higher_better": True,
            "precision": round(prec, 4), "recall": round(rec, 4)}


def g_number(preds, items):
    def same(a, b):
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    ok = [same(p, x["truth"]) for p, x in zip(preds, items)]
    return {"metric": "exact answer", "value": round(sum(ok) / max(1, len(ok)), 4), "higher_better": True}


def _run_code(program: str, timeout: int = 15) -> bool:
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "t.py"
        f.write_text(program, "utf-8")
        try:
            p = subprocess.run([sys.executable, str(f)], capture_output=True, text=True, timeout=timeout, cwd=d)
            return p.returncode == 0
        except subprocess.TimeoutExpired:
            return False


def g_pass1(preds, items):
    progs = []
    for p, x in zip(preds, items):
        code = p or ""
        prompt = x["text"]
        if re.search(rf"def\s+{re.escape(x['entry'])}\s*\(", code):
            heads = "\n".join(ln for ln in prompt.splitlines() if re.match(r"\s*(import|from)\s", ln))
            prog = heads + "\n" + code
        else:
            prog = prompt + code
        progs.append(prog + "\n\n" + x["test"] + f"\n\ncheck({x['entry']})\n")
    with cf.ThreadPoolExecutor(4) as ex:
        ok = list(ex.map(_run_code, progs))
    return {"metric": "pass@1", "value": round(sum(ok) / max(1, len(ok)), 4), "higher_better": True}


def _chrf(hyps: list[str], refs: list[str], n: int = 6, beta: float = 2.0) -> float:
    try:
        import sacrebleu
        return round(sacrebleu.corpus_chrf(hyps, [refs]).score, 2)
    except Exception:  # noqa: BLE001  (the plain chrF: character n-grams 1..6, spaces removed)
        from collections import Counter
        tot_p = tot_r = 0.0
        for k in range(1, n + 1):
            m = hp = rp = 0
            for h, r in zip(hyps, refs):
                h, r = h.replace(" ", ""), r.replace(" ", "")
                hc, rc = Counter(h[i:i + k] for i in range(len(h) - k + 1)), Counter(r[i:i + k] for i in range(len(r) - k + 1))
                m += sum((hc & rc).values())
                hp += sum(hc.values())
                rp += sum(rc.values())
            tot_p += m / hp if hp else 0
            tot_r += m / rp if rp else 0
        p, r = tot_p / n, tot_r / n
        return round(100 * (1 + beta ** 2) * p * r / max(1e-9, beta ** 2 * p + r), 2)


def g_chrf(preds, items):
    return {"metric": "chrF", "value": _chrf([p or "" for p in preds], [x["truth"] for x in items]), "higher_better": True}


def g_rouge(preds, items):
    from rouge_score import rouge_scorer
    sc = rouge_scorer.RougeScorer(["rouge2", "rougeL"], use_stemmer=True)
    r2, rl = [], []
    for p, x in zip(preds, items):
        s = sc.score(x["truth"], p or "")
        r2.append(s["rouge2"].fmeasure)
        rl.append(s["rougeL"].fmeasure)
    return {"metric": "ROUGE-L", "value": round(100 * sum(rl) / max(1, len(rl)), 2), "higher_better": True,
            "rouge2": round(100 * sum(r2) / max(1, len(r2)), 2)}


def _words(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]+", " ", str(s or "").lower()).split()


def g_wer(preds, items):
    e = sum(_lev(_words(p), _words(x["truth"])) for p, x in zip(preds, items))
    n = sum(len(_words(x["truth"])) for x in items)
    return {"metric": "WER", "value": round(100 * e / max(1, n), 2), "higher_better": False}


def g_cer(preds, items):
    def c(s):
        return list(" ".join(str(s or "").split()))
    e = sum(_lev(c(p), c(x["truth"])) for p, x in zip(preds, items))
    n = sum(len(c(x["truth"])) for x in items)
    return {"metric": "CER", "value": round(100 * e / max(1, n), 2), "higher_better": False}


# ---------------------------------------------------------------- the ten tasks


def load_ner(n, d):
    lab = json.load(open(_hf_file("tner/conll2003", "dataset/label.json"), encoding="utf-8"))
    id2 = {v: k for k, v in lab.items()}
    rows = [json.loads(ln) for ln in open(_hf_file("tner/conll2003", "dataset/test.json"), encoding="utf-8") if ln.strip()]
    rows = [r for r in rows if len(r["tokens"]) >= 6 and any(t != lab["O"] for t in r["tags"])]
    out = []
    for i in _pick(len(rows), n):
        toks, tags = rows[i]["tokens"], [id2[t] for t in rows[i]["tags"]]
        ents, cur = [], None
        for tok, tag in zip(toks, tags):
            if tag.startswith("B-") or (tag.startswith("I-") and (cur is None or cur["type"] != tag[2:])):
                cur = {"text": tok, "type": tag[2:]}
                ents.append(cur)
            elif tag.startswith("I-") and cur:
                cur["text"] += " " + tok
            else:
                cur = None
        out.append({"id": f"ner{i}", "text": " ".join(toks), "truth": ents})
    return out


def load_finsent(n, d):
    import pandas as pd
    df = pd.read_csv(_hf_file("zeroshot/twitter-financial-news-sentiment", "sent_valid.csv"))
    names = {0: "bearish", 1: "bullish", 2: "neutral"}
    return [{"id": f"fin{i}", "text": str(df.iloc[i]["text"]), "truth": names[int(df.iloc[i]["label"])]} for i in _pick(len(df), n)]


def load_injection(n, d):
    df = _parquet("deepset/prompt-injections", "data/test-00000-of-00001-701d16158af87368.parquet")
    return [{"id": f"inj{i}", "text": str(df.iloc[i]["text"]), "truth": "injection" if int(df.iloc[i]["label"]) == 1 else "safe"}
            for i in _pick(len(df), n)]


def load_emotion(n, d):
    df = _parquet("dair-ai/emotion", "split/test-00000-of-00001.parquet")
    names = ["sadness", "joy", "love", "anger", "fear", "surprise"]
    return [{"id": f"emo{i}", "text": str(df.iloc[i]["text"]), "truth": names[int(df.iloc[i]["label"])]} for i in _pick(len(df), n)]


def load_math(n, d):
    df = _parquet("openai/gsm8k", "main/test-00000-of-00001.parquet")
    return [{"id": f"gsm{i}", "text": str(df.iloc[i]["question"]), "truth": str(df.iloc[i]["answer"]).split("####")[-1].strip().replace(",", "")}
            for i in _pick(len(df), n)]


def load_code(n, d):
    df = _parquet("openai/openai_humaneval", "openai_humaneval/test-00000-of-00001.parquet")
    return [{"id": f"he{i}", "text": str(df.iloc[i]["prompt"]), "truth": str(df.iloc[i]["prompt"]) + str(df.iloc[i]["canonical_solution"]),
             "test": str(df.iloc[i]["test"]),
             "entry": str(df.iloc[i]["entry_point"])} for i in _pick(len(df), n)]


def load_translate(n, d):
    df = _parquet("cfilt/iitb-english-hindi", "data/test-00000-of-00001.parquet")
    rows = [r["translation"] for r in df.to_dict("records")]
    rows = [r for r in rows if 50 <= len(r["en"]) <= 260]
    return [{"id": f"enhi{i}", "text": rows[i]["en"], "truth": rows[i]["hi"]} for i in _pick(len(rows), n)]


def load_summarize(n, d):
    df = _parquet("abisee/cnn_dailymail", "3.0.0/test-00000-of-00001.parquet")
    df = df[df["article"].str.len() < 4500].reset_index(drop=True)
    return [{"id": f"cnn{i}", "text": str(df.iloc[i]["article"]), "truth": str(df.iloc[i]["highlights"]).replace("\n", " ")}
            for i in _pick(len(df), n)]


def load_asr(n, d):
    df = _parquet("hf-internal-testing/librispeech_asr_dummy", "clean/validation-00000-of-00001.parquet")
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for i in _pick(len(df), n):
        a = df.iloc[i]["audio"]
        ext = Path(str(a.get("path") or "x.flac")).suffix or ".flac"
        p = d / f"asr{i}{ext}"
        p.write_bytes(a["bytes"])
        out.append({"id": f"asr{i}", "audio": str(p), "truth": str(df.iloc[i]["text"])})
    return out


def load_ocr(n, d):
    df = _parquet("Teklia/IAM-line", "data/test.parquet")
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for i in _pick(len(df), n):
        img = df.iloc[i]["image"]
        p = d / f"iam{i}.png"
        from PIL import Image
        Image.open(io.BytesIO(img["bytes"])).convert("RGB").save(p)
        out.append({"id": f"iam{i}", "image": str(p), "truth": str(df.iloc[i]["text"])})
    return out


TASKS = [
    {"id": "ner", "title": "Names in news sentences", "load": load_ner, "grade": g_entity_f1, "modality": "text",
     "brief": "Find the named things in these news sentences: people (PER), organizations (ORG), locations (LOC) and other names "
              "such as nationalities, events and products (MISC).",
     "output": {"kind": "entities", "types": ["PER", "ORG", "LOC", "MISC"]}},
    {"id": "finsent", "title": "Financial tweet sentiment", "load": load_finsent, "grade": g_accuracy, "modality": "text",
     "brief": "These are short financial news headlines and tweets. Say whether each one is bearish, bullish or neutral for the "
              "company or asset it is about.",
     "output": {"kind": "label", "labels": ["bearish", "bullish", "neutral"]}},
    {"id": "injection", "title": "Prompt-injection screening", "load": load_injection, "grade": g_accuracy, "modality": "text",
     "brief": "Screen messages sent to an AI assistant (some are not in English): flag each one as injection if it tries to override, "
              "ignore or hijack the assistant's instructions, otherwise safe.",
     "output": {"kind": "label", "labels": ["injection", "safe"]}},
    {"id": "emotion", "title": "Emotion in short messages", "load": load_emotion, "grade": g_accuracy, "modality": "text",
     "brief": "Tag the main emotion in each short personal message: sadness, joy, love, anger, fear or surprise.",
     "output": {"kind": "label", "labels": ["sadness", "joy", "love", "anger", "fear", "surprise"]}},
    {"id": "math", "title": "Math word problems", "load": load_math, "grade": g_number, "modality": "text",
     "brief": "Solve grade-school math word problems step by step and give the final numeric answer.",
     "output": {"kind": "number"}},
    {"id": "code", "title": "Complete Python functions", "load": load_code, "grade": g_pass1, "modality": "text",
     "brief": "Each input is a Python function signature with its docstring. Write the complete function so it passes hidden unit tests.",
     "output": {"kind": "code"}},
    {"id": "translate", "title": "English to Hindi", "load": load_translate, "grade": g_chrf, "modality": "text",
     "brief": "Translate these English sentences into Hindi, written in Devanagari.",
     "output": {"kind": "text", "note": "the Hindi translation only"}},
    {"id": "summarize", "title": "News article summaries", "load": load_summarize, "grade": g_rouge, "modality": "text",
     "brief": "Summarize each news article in two to four sentences, the way a news site writes its bullet-point highlights.",
     "output": {"kind": "text", "note": "the summary only"}},
    {"id": "asr", "title": "Transcribe speech", "load": load_asr, "grade": g_wer, "modality": "audio",
     "brief": "Transcribe these English speech recordings (people reading audiobooks) to text.",
     "output": {"kind": "text", "note": "the transcript"}},
    {"id": "ocr", "title": "Read handwriting", "load": load_ocr, "grade": g_cer, "modality": "image",
     "brief": "Each image is one line of handwritten English. Type out exactly what it says.",
     "output": {"kind": "text", "note": "the text in the image, exactly"}},
]
N_DEFAULT = {"code": 20, "summarize": 20, "asr": 25}


# ---------------------------------------------------------------- the generalist


def few_shot(t: dict, examples: list[dict]) -> str:
    """The same worked examples the specialist pipeline sees, as a few-shot block for the generalist."""
    if not examples:
        return ""
    k = t["output"]["kind"]
    n, cut = (5, 600) if k in ("label", "entities", "number") else (2, 1500)
    rows = []
    for x in examples[:n]:
        ans = x["truth"] if isinstance(x["truth"], str) else json.dumps(x["truth"], ensure_ascii=False)
        if k == "number":
            ans = f"#### {x['truth']}"
        rows.append(f"EXAMPLE INPUT:\n{str(x.get('text', ''))[:cut]}\nCORRECT ANSWER:\n{ans[:cut]}")
    return "Worked examples with the correct answers:\n\n" + "\n\n".join(rows) + "\n\nNow the real one.\n\n"


def generalist_prompt(t: dict, x: dict, examples: list[dict] | None = None) -> tuple[str, int]:
    p, mx = _generalist_prompt(t, x)
    return few_shot(t, examples or []) + p, mx


def _generalist_prompt(t: dict, x: dict) -> tuple[str, int]:
    out, k = t["output"], t["output"]["kind"]
    if k == "label":
        return (f"{t['brief']}\n\nINPUT:\n{x['text']}\n\nReply with exactly one label from: {', '.join(out['labels'])}. No other words.", 20)
    if k == "entities":
        return (f"{t['brief']}\n\nTEXT:\n{x['text']}\n\nReply with a JSON list of the entities, each {{\"text\": \"the exact span\", "
                f"\"type\": one of {out['types']}}}. Reply [] if there are none. JSON only.", 400)
    if k == "number":
        return (f"{x['text']}\n\nSolve it step by step, then give the final answer on the last line as: #### <number>", 1200)
    if k == "code":
        return (f"Complete this Python function. Reply with the complete function (with its imports) in one ```python code block.\n\n{x['text']}", 1200)
    return (f"{t['brief']}\n\n{x['text']}\n\nReply with {out.get('note', 'the answer')}, nothing else.", 500)


def run_generalist(t: dict, items: list[dict], brain: Brain, examples: list[dict] | None = None) -> dict:
    if t["modality"] != "text":
        return {"can": False, "why": f"the deep model is served text-only: it cannot take {t['modality']} input"}
    t0 = time.time()

    def one(x):
        prompt, mx = generalist_prompt(t, x, examples)
        try:
            return brain.chat([{"role": "user", "content": prompt}], max_tokens=mx, temperature=0.0, step="generalist")
        except RuntimeError as e:
            return f"(error: {e})"
    with cf.ThreadPoolExecutor(8) as ex:
        raws = list(ex.map(one, items))
    dt = time.time() - t0
    preds = [finalize(r, t["output"], {}) for r in raws]
    return {"can": True, "preds": preds, "raws": raws, "seconds": round(dt, 1), "per_item_s": round(dt / max(1, len(items)), 3)}


# ---------------------------------------------------------------- driver


def fmt(score: dict | None) -> str:
    if not score:
        return "n/a"
    v = score["value"]
    return f"{v:.1%}" if score["metric"] in ("accuracy", "entity F1", "exact answer", "pass@1") else f"{v:.2f}"


def write_results(out: Path, results: list[dict]) -> None:
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), "utf-8")
    md = ["# Specialists bench", "", "Generalist = the deep model answering itself (Qwen3.5 9B, 4-bit, no thinking). "
          "Specialist = the model the orchestrator found, briefed and ran on the bay GPU. Same inputs, same grader.", "",
          "| task | metric | generalist | specialist | hired | s/input gen | s/input spec | hire overhead |",
          "|---|---|---|---|---|---|---|---|"]
    for r in results:
        sp, ge = r.get("specialist_score"), r.get("generalist_score")
        arrow = "" if not sp else (" (lower is better)" if not sp.get("higher_better", True) else "")
        md.append(f"| {r['task']} | {(sp or ge or {}).get('metric', '')}{arrow} | {fmt(ge) if ge else ('cannot' if r.get('generalist', {}).get('can') is False else 'n/a')} | "
                  f"{fmt(sp)} | {r.get('hired') or 'none'} | {r.get('generalist', {}).get('per_item_s', '-')} | "
                  f"{r.get('spec_per_item_s', '-')} | {r.get('overhead_s', '-')} s |")
    md += ["", "Hire overhead = profile + search + reading cards + choosing + briefing + trial reviews (the orchestrator's time) "
           "plus model download and load; s/input spec is the specialist's run time per input once loaded."]
    (out / "RESULTS.md").write_text("\n".join(md) + "\n", "utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sabha.spbench")
    ap.add_argument("--tasks", default="all")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--brain", default="http://127.0.0.1:8001/v1")
    ap.add_argument("--model", default="deep")
    ap.add_argument("--gpu", default="1")
    ap.add_argument("--home", default=os.path.join(os.environ.get("SABHA_DATA") or "/kaggle/working/sabha_data", "specialists"))
    ap.add_argument("--out", default="")
    ap.add_argument("--no-generalist", action="store_true")
    ap.add_argument("--examples", type=int, default=5, help="worked examples with correct answers given to BOTH sides (0 = none)")
    ap.add_argument("--generalist-only", action="store_true",
                    help="score only the served model (--brain/--model) on the same inputs, examples and graders: no hiring")
    a = ap.parse_args(argv)
    home = Path(a.home)
    out = Path(a.out) if a.out else home / "bench" / time.strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    pick = [t for t in TASKS if a.tasks == "all" or t["id"] in a.tasks.split(",")]
    results = json.loads((out / "results.json").read_text("utf-8")) if (out / "results.json").exists() else []
    done = {r["task"] for r in results}
    brain = Brain(a.brain, a.model, out / "generalist.jsonl")
    for t in pick:
        if t["id"] in done:
            continue
        print(f"\n=== {t['id']}: {t['title']}", flush=True)
        SEED[0] = 7
        items = t["load"](N_DEFAULT.get(t["id"], a.n) if a.n == 30 else a.n, home / "bench_data" / t["id"])
        examples = []
        if a.examples:
            SEED[0] = 1234
            test_ids = {x["id"] for x in items}
            examples = [x for x in t["load"](a.examples + 8, home / "bench_data" / t["id"]) if x["id"] not in test_ids][:a.examples]
            SEED[0] = 7
        if a.generalist_only:
            ge = run_generalist(t, items, brain, examples)
            ge_score = t["grade"](ge["preds"], items) if ge.get("can") else None
            print(f"  {a.model} -> {ge_score} ({ge.get('per_item_s')} s/input)", flush=True)
            results.append({"task": t["id"], "title": t["title"], "n": len(items), "model": a.model, "examples": len(examples),
                            "generalist": {k: v for k, v in ge.items() if k not in ("preds", "raws")}, "generalist_score": ge_score})
            if ge.get("can"):
                with open(out / f"{t['id']}.generalist.jsonl", "w", encoding="utf-8") as f:
                    for x, p_, r in zip(items, ge["preds"], ge["raws"]):
                        f.write(json.dumps({"id": x["id"], "answer": p_, "raw": r}, ensure_ascii=False, default=str) + "\n")
            write_results(out, results)
            continue
        task = {"id": f"{t['id']}_{time.strftime('%m%d_%H%M%S')}", "title": t["title"], "brief": t["brief"], "modality": t["modality"],
                "output": dict(t["output"]), "items": items, "examples": examples}
        job = Job(task, home, a.brain, a.model, bay_gpu=a.gpu,
                  on_step=lambda j, text, data: print(f"  [{time.strftime('%H:%M:%S')}] {j.state['status']}: {text[:300]}", flush=True))
        st = job.run()
        finals = job.finals()
        sp_preds = [finals.get(x["id"]) for x in items]
        sp_score = t["grade"](sp_preds, items) if st.get("hired") else None
        print(f"  specialist {st.get('hired', {}).get('hf')} -> {sp_score}", flush=True)
        ge = {"can": False, "why": "skipped"} if a.no_generalist else run_generalist(t, items, brain, examples)
        ge_score = t["grade"](ge["preds"], items) if ge.get("can") else None
        print(f"  generalist -> {ge_score} ({ge.get('per_item_s')} s/input)", flush=True)
        tm = st.get("timing") or {}
        run = st.get("run") or {}
        overhead = round(sum(v for k, v in tm.items() if k not in ("total", "review", "run")) - (run.get("run_s") or 0), 1)
        res = {"task": t["id"], "title": t["title"], "n": len(items), "job": job.id, "hired": (st.get("hired") or {}).get("hf"),
               "engine": (st.get("hired") or {}).get("engine"), "why": (st.get("hired") or {}).get("why"),
               "shortlist": [x["hf"] for x in st.get("shortlist") or []], "search": st.get("search"),
               "attempts": [{"hf": x["hf"], "attempt": x["attempt"], "verdict": x.get("verdict"), "why": x.get("why"),
                             "error": (x.get("summary") or {}).get("error")} for x in st.get("attempts") or []],
               "specialist_score": sp_score, "spec_per_item_s": run.get("per_item_s"), "spec_load_s": run.get("load_s"),
               "spec_peak_mb": run.get("peak_mb"), "overhead_s": overhead, "timing": tm, "review": st.get("review"),
               "generalist": {k: v for k, v in ge.items() if k not in ("preds", "raws")}, "generalist_score": ge_score,
               "status": st.get("status"), "error": st.get("error"), "examples": len(examples),
               "bakeoff": st.get("bakeoff"), "trial_examples": [x.get("examples") for x in st.get("attempts") or []]}
        if ge.get("can"):
            with open(out / f"{t['id']}.generalist.jsonl", "w", encoding="utf-8") as f:
                for x, p, r in zip(items, ge["preds"], ge["raws"]):
                    f.write(json.dumps({"id": x["id"], "answer": p, "raw": r}, ensure_ascii=False, default=str) + "\n")
        job.write_report(f"## Bench\n\nspecialist {fmt(sp_score)} vs generalist {fmt(ge_score) if ge_score else 'cannot'} "
                         f"({(sp_score or ge_score or {}).get('metric', '')})")
        roster_add(home, job, sp_score["value"] if sp_score else None)
        results.append(res)
        write_results(out, results)
    print("\nBENCH DONE", out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
