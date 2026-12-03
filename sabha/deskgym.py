"""deskgym: questions about the owner's own tables whose answers the hub can check exactly. It tests which model
does the desk's work best (the exam), and it is the reward for training agents with RL (scripts/train_grpo.py).
PROTOCOL.md section 27.

Questions come from the drive's tables (sabha/desktools.connect). For each table the gym finds category columns (a
few to a few hundred distinct values), number columns and date columns, and fills templates:
    count     How many rows have {cat} = '{v}'?
    sum       What is the total {num} where {cat} = '{v}'?
    avg       What is the average {num} where {cat} = '{v}'?
    maxv      What is the largest single {num} where {cat} = '{v}'?
    top       Which {cat} has the largest total {num}?
    distinct  How many different values of {cat} are there?
    over      How many rows have {num} greater than {x}?
    month     What is the total {num} in {YYYY-MM} (by {date})?
    share     What percent of all {num} comes from {cat} = '{v}'?
The truth is a query the gym writes itself and runs in DuckDB, so every answer is exact.

A model answers with one SQL query. score() runs it (read-only, with a time limit) and looks for the truth in the
first row of its result: a number within 0.5 % (or 0.01), or the same text. Reward: 1.0 right, 0.2 the query ran but
the answer is wrong, 0.0 no query or an error. These are the same rules the desk's verifier uses on real findings:
a number counts only if a query the hub ran again produced it.

CLI (on the box, SABHA_DRIVE set):
    python -m sabha.deskgym questions [--n 12] [--seed 0] [--table T]   print questions with their truth
    python -m sabha.deskgym export --n 500 --out gym.jsonl [--seed 0]      prompts + truth, for training
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import threading
import time
from pathlib import Path

from .desktools import catalog, connect

SYSTEM = ("You answer questions about a table by writing ONE DuckDB SQL query. Reply with the query in a ```sql block "
          "and nothing else. Quote column names that have spaces or capitals with double quotes. "
          "The query's first row must hold the answer.")
NUM_TYPES = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "FLOAT", "DOUBLE", "DECIMAL", "REAL", "UBIGINT", "UINTEGER")
DATE_TYPES = ("DATE", "TIMESTAMP")
KINDS = ("count", "sum", "avg", "maxv", "top", "distinct", "over", "month", "share")
SQL_BLOCK = re.compile(r"```(?:sql|duckdb)?\s*(.*?)```", re.S | re.I)
WRITE_SQL = re.compile(r"\b(insert|update|delete|drop|create|alter|attach|copy|export|install|load|pragma|set|call)\b", re.I)


def q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def lit(v) -> str:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _kind_of(t: str) -> str:
    t = t.upper()
    if t.startswith(NUM_TYPES):
        return "num"
    if t.startswith(DATE_TYPES):
        return "date"
    if t.startswith(("VARCHAR", "TEXT", "STRING", "BOOLEAN", "ENUM")):
        return "text"
    return ""


def schema(con, table: str, rows: int = 3) -> dict:
    cols = [(c[0], str(c[1])) for c in con.execute(f"DESCRIBE {q(table)}").fetchall()]
    sample = con.execute(f"SELECT * FROM {q(table)} LIMIT {rows}").fetchall()
    n = con.execute(f"SELECT count(*) FROM {q(table)}").fetchone()[0]
    return {"table": table, "rows": int(n), "columns": cols, "sample": [[_cell(v) for v in r] for r in sample]}


def _cell(v):
    if v is None or isinstance(v, (int, float, str, bool)):
        return v if not isinstance(v, str) else v[:40]
    return str(v)[:40]


def schema_text(s: dict) -> str:
    lines = [f'Table "{s["table"]}" ({s["rows"]:,} rows). Columns:']
    lines += [f"  {q(c)} {t}" for c, t in s["columns"]]
    lines.append("First rows:")
    lines += ["  " + json.dumps(r, ensure_ascii=False, default=str) for r in s["sample"]]
    return "\n".join(lines)


def prompt_of(item: dict) -> list[dict]:
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": schema_text(item["schema"]) + "\n\nQuestion: " + item["question"]}]


# ---------------------------------------------------------------- questions

def _profile(con, table: str) -> dict:
    s = schema(con, table)
    cats, nums, dates = [], [], []
    for c, t in s["columns"]:
        k = _kind_of(t)
        if k == "num":
            nums.append(c)
        elif k == "date":
            dates.append(c)
        elif k == "text":
            d = con.execute(f"SELECT approx_count_distinct({q(c)}) FROM {q(table)}").fetchone()[0] or 0
            if 2 <= d <= 400:
                cats.append(c)
    return {"schema": s, "cats": cats, "nums": nums, "dates": dates}


def _top_values(con, table: str, col: str, k: int = 12) -> list:
    return [r[0] for r in con.execute(f"SELECT {q(col)} FROM {q(table)} WHERE {q(col)} IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC LIMIT {k}").fetchall()]


def make_questions(n: int = 20, seed: int = 0, tables: list[str] | None = None, cat: dict | None = None) -> list[dict]:
    """n questions spread over the drive's tables and over the kinds, each with its truth query and value."""
    cat = cat or catalog()
    con = connect(cat)
    names = [t["name"] for t in cat.get("tables", []) if not tables or t["name"] in tables]
    rng = random.Random(seed)
    profs = {}
    for t in names:
        try:
            p = _profile(con, t)
        except Exception:  # noqa: BLE001 (a table DuckDB cannot describe is skipped)
            continue
        if p["nums"] or p["cats"]:
            profs[t] = p
    if not profs:
        return []
    out, seen, tries = [], set(), 0
    while len(out) < n and tries < n * 30:
        tries += 1
        t = rng.choice(sorted(profs))
        p = profs[t]
        kind = rng.choice(KINDS)
        item = _one(con, t, p, kind, rng)
        if not item or item["question"] in seen:
            continue
        try:
            row = con.execute(item["truth_sql"]).fetchone()
        except Exception:  # noqa: BLE001
            continue
        if not row or row[0] is None or (isinstance(row[0], float) and math.isnan(row[0])):
            continue
        if kind == "top" and _tied(con, item):  # seen in the first exam: two regions with the same total, either is right
            continue
        truth = row[0]
        if isinstance(truth, float):
            truth = round(truth, 4)
        elif not isinstance(truth, (int, str)):
            truth = str(truth)
        seen.add(item["question"])
        item.update(truth=truth, schema=p["schema"], id=f"g{seed}-{len(out)}")
        out.append(item)
    return out


def _tied(con, item: dict) -> bool:
    """A "which X has the largest total" question whose top two totals are equal has no single right answer."""
    m = re.match(r"SELECT (\S+) FROM (\S+) WHERE .* ORDER BY (sum\(.*\)) DESC NULLS LAST LIMIT 1$", item["truth_sql"])
    if not m:
        return False
    c, t, agg = m.groups()
    top = con.execute(f"SELECT {agg} AS s FROM {t} WHERE {c} IS NOT NULL GROUP BY {c} ORDER BY s DESC NULLS LAST LIMIT 2").fetchall()
    return len(top) == 2 and top[0][0] is not None and top[1][0] is not None and matches(top[0][0], top[1][0])


def _one(con, t: str, p: dict, kind: str, rng: random.Random) -> dict | None:
    T = q(t)
    if kind in ("count", "sum", "avg", "maxv", "share") and p["cats"]:
        c = rng.choice(p["cats"])
        vals = _top_values(con, t, c)
        if not vals:
            return None
        v = rng.choice(vals)
        where = f"{q(c)} = {lit(v)}"
        if kind == "count":
            return {"kind": kind, "table": t, "question": f"How many rows have {c} = '{v}'?", "truth_sql": f"SELECT count(*) FROM {T} WHERE {where}"}
        if not p["nums"]:
            return None
        m = rng.choice(p["nums"])
        if kind == "sum":
            return {"kind": kind, "table": t, "question": f"What is the total {m} where {c} = '{v}'?", "truth_sql": f"SELECT sum({q(m)}) FROM {T} WHERE {where}"}
        if kind == "avg":
            return {"kind": kind, "table": t, "question": f"What is the average {m} where {c} = '{v}'?", "truth_sql": f"SELECT avg({q(m)}) FROM {T} WHERE {where}"}
        if kind == "maxv":
            return {"kind": kind, "table": t, "question": f"What is the largest single {m} where {c} = '{v}'?", "truth_sql": f"SELECT max({q(m)}) FROM {T} WHERE {where}"}
        return {"kind": kind, "table": t, "question": f"What percent of all {m} comes from rows with {c} = '{v}'? (0 to 100)",
                "truth_sql": f"SELECT 100.0 * sum({q(m)}) FILTER (WHERE {where}) / sum({q(m)}) FROM {T}"}
    if kind == "top" and p["cats"] and p["nums"]:
        c, m = rng.choice(p["cats"]), rng.choice(p["nums"])
        return {"kind": kind, "table": t, "question": f"Which {c} has the largest total {m}?",
                "truth_sql": f"SELECT {q(c)} FROM {T} WHERE {q(c)} IS NOT NULL GROUP BY 1 ORDER BY sum({q(m)}) DESC NULLS LAST LIMIT 1"}
    if kind == "distinct" and p["cats"]:
        c = rng.choice(p["cats"])
        return {"kind": kind, "table": t, "question": f"How many different values of {c} are there (not counting empty ones)?",
                "truth_sql": f"SELECT count(DISTINCT {q(c)}) FROM {T}"}
    if kind == "over" and p["nums"]:
        m = rng.choice(p["nums"])
        x = con.execute(f"SELECT quantile_cont({q(m)}, {rng.choice([0.5, 0.75, 0.9, 0.99])}) FROM {T}").fetchone()[0]
        if x is None:
            return None
        x = round(float(x), 2) if abs(float(x)) < 1000 else int(round(float(x)))
        return {"kind": kind, "table": t, "question": f"How many rows have {m} greater than {x}?", "truth_sql": f"SELECT count(*) FROM {T} WHERE {q(m)} > {x}"}
    if kind == "month" and p["dates"] and p["nums"]:
        d, m = rng.choice(p["dates"]), rng.choice(p["nums"])
        months = [r[0] for r in con.execute(f"SELECT strftime({q(d)}, '%Y-%m') AS ym FROM {T} WHERE {q(d)} IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall()]
        if not months:
            return None
        ym = rng.choice(months)
        return {"kind": kind, "table": t, "question": f"What is the total {m} in {ym} (by {d})?",
                "truth_sql": f"SELECT sum({q(m)}) FROM {T} WHERE strftime({q(d)}, '%Y-%m') = '{ym}'"}
    return None


# ---------------------------------------------------------------- scoring

def extract_sql(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = SQL_BLOCK.findall(text)
    if m:
        return m[-1].strip().rstrip(";").strip()
    m = re.search(r"((?:WITH|SELECT)\b.*)", text, re.S | re.I)
    return m.group(1).strip().split(";")[0].strip() if m else ""


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def matches(truth, cell) -> bool:
    tn, cn = _num(truth), _num(cell)
    if tn is not None and cn is not None:
        return abs(tn - cn) <= max(0.01, abs(tn) * 0.005)
    return str(truth).strip().lower() == str(cell).strip().lower()


def run_readonly(con, sql: str, timeout: float = 20.0):
    """(first row, error). Only a single read query is run; a slow one is interrupted."""
    if not sql:
        return None, "no SQL in the answer"
    if WRITE_SQL.search(re.sub(r"'[^']*'", "''", sql)):
        return None, "only read queries are allowed"
    timer = threading.Timer(timeout, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        return cur.fetchone(), ""
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
    finally:
        timer.cancel()


def score(item: dict, answer: str, con=None) -> dict:
    """The reward for one answer: 1.0 right, 0.2 ran but wrong, 0.0 no query or an error."""
    con = con or connect()
    sql = extract_sql(answer)
    row, err = run_readonly(con, sql)
    if err:
        return {"reward": 0.0, "sql": sql, "got": None, "error": err}
    got = list(row) if row else []
    ok = any(matches(item["truth"], c) for c in got[:6])
    return {"reward": 1.0 if ok else 0.2, "sql": sql, "got": [_cell(c) for c in got[:6]], "error": ""}


# ---------------------------------------------------------------- exam (run by the hub)

async def exam(hub, rec: dict, save) -> None:
    """Ask every model in rec["models"] every question; score each answer. Models run side by side."""
    import asyncio

    from .talk import ChatError, stream_chat
    items = await asyncio.to_thread(make_questions, int(rec["n"]), int(rec["seed"]), rec.get("tables") or None)
    rec["questions"] = len(items)
    if not items:
        rec.update(status="failed", error="no table on the drive to ask about")
        save(rec)
        return
    con_lock = asyncio.Lock()
    con = await asyncio.to_thread(connect)

    async def one_model(role: str) -> None:
        model = hub.nirmana._model_for(role)
        res = rec["models"][role]
        if model is None:
            res.update(status="failed", error=f"no model {role} on this box")
            return
        if not rec.get("think"):
            model = {**model, "extra_body": {**(model.get("extra_body") or {}), "chat_template_kwargs": {"enable_thinking": False}}}
        res.update(status="running", name=model.get("name"))
        for it in items:
            t0 = time.time()
            try:
                text, _, usage = await stream_chat(hub.http, model, prompt_of(it), max_tokens=600 if not rec.get("think") else 3000, timeout_s=300)
            except ChatError as e:
                text, usage = "", None
                res.setdefault("errors", 0)
                res["errors"] += 1
                err = str(e)[:200]
            else:
                err = ""
            async with con_lock:
                s = await asyncio.to_thread(score, it, text, con)
            s["error"] = err or s["error"]
            res["results"].append({"id": it["id"], "kind": it["kind"], "table": it["table"], "question": it["question"], "truth": it["truth"],
                                   "truth_sql": it["truth_sql"], "answer_sql": s["sql"], "got": s["got"], "reward": s["reward"],
                                   "error": s["error"], "seconds": round(time.time() - t0, 2)})
            rs = [r["reward"] for r in res["results"]]
            res.update(done=len(rs), accuracy=round(sum(1 for r in rs if r >= 1.0) / len(rs), 3), mean_reward=round(sum(rs) / len(rs), 3),
                       ran=round(sum(1 for r in rs if r > 0) / len(rs), 3))
            save(rec)
        res["status"] = "done"

    await asyncio.gather(*(one_model(r) for r in rec["models"]))
    rec["status"] = "done"
    save(rec)


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="deskgym")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("questions")
    a1.add_argument("--n", type=int, default=12)
    a1.add_argument("--seed", type=int, default=0)
    a1.add_argument("--table", action="append")
    a2 = sub.add_parser("export")
    a2.add_argument("--n", type=int, default=500)
    a2.add_argument("--seed", type=int, default=0)
    a2.add_argument("--table", action="append")
    a2.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    items = make_questions(a.n, a.seed, a.table)
    if a.cmd == "questions":
        for it in items:
            print(f"[{it['kind']:8}] {it['question']}\n           truth = {it['truth']!r}   ({it['truth_sql']})")
        print(f"\n{len(items)} questions")
        return 0
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps({**it, "messages": prompt_of(it)}, ensure_ascii=False, default=str) + "\n")
    print(f"wrote {len(items)} items to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
