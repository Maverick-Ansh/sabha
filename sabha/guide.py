"""The guide: a coach that walks the owner through a research report while they read it (PROTOCOL.md section 22).

The page is cut into parts ("chunks") in the browser (web/js/guide.js), because the page is what gets highlighted
and pointed at; the parts come here once when the reader opens. From then on the hub:

- plans a walkthrough: 5-8 stops, each a part, a title, why it matters, the exact words to mark on the page and two
  questions a reader is likely to have there (the deep model, started in the background the moment the reader opens,
  cached per report text; a plan from the section kinds stands in when no model can do it);
- predicts the questions a reader has at the part they stopped on (the fast reader model, cached per part);
- answers questions, streamed back as NDJSON lines, from what is on the reader's screen, what they have read, a
  running summary of the talk so far, the outline of the whole report and the parts a search finds for the question.
  Answers cite parts as [c12]; "take me to ..." questions start with a line `GO c12` and the page goes there.

Context grows without overflowing: the newest turns stay word for word, older ones are folded into a short summary
by the reader model after an answer (in the background), the outline (every part's heading and first words) is
always there, and only the parts that matter for this question go in whole. The conversation, what was read, the
plan and the predictions are kept per report in <data>/guide/<key>.json, so the guide remembers you next time.
Every model call is recorded for Conversations (GET /api/exchanges/guide/<key>).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from collections import Counter

from aiohttp import web

from . import exchanges
from .recall import words
from .talk import ChatError, stream_chat
from .util import ApiError

log = logging.getLogger("sabha.guide")

MAX_CHUNKS = 400
CHUNK_CHARS = 3000
KEEP_TURNS = 4          # turns that stay word for word in the prompt; older ones are folded into the summary
FOLD_AFTER = 2          # fold once this many turns have left the verbatim window
PARTS_CHARS = 9000      # the parts quoted in full for one question
SESSIONS_MAX = 24

# section title -> kind (the same families as SECTION_KIND in web/js/report.js) and how much a reader needs it
KINDS = [
    (re.compile(r"^the answer", re.I), "answer", 3), (re.compile(r"^key findings", re.I), "findings", 3),
    (re.compile(r"^how the papers compare|^papers so far", re.I), "compare", 2), (re.compile(r"^experiments", re.I), "exps", 2),
    (re.compile(r"^what is still open|^where we stand", re.I), "open", 2), (re.compile(r"^synthesis", re.I), "synth", 2),
    (re.compile(r"^how the run went", re.I), "run", 1), (re.compile(r"^the papers", re.I), "dossier", 1),
    (re.compile(r"^wave log", re.I), "waves", 1), (re.compile(r"^from the lab notebook", re.I), "notes", 1),
]
WHY = {
    "answer": "This is the report's answer to your question, with how sure the team is. Everything after it is the evidence.",
    "findings": "A key finding: one claim the answer stands on, with the numbers behind it.",
    "compare": "The papers side by side: where the numbers really differ and where they only look different.",
    "exps": "An experiment worth running next: what it would show and what result would change the answer.",
    "open": "What the evidence does not settle yet. Read this before you act on the answer.",
    "synth": "How the tracks fit together into one picture.",
}
ASK = {
    "answer": ["Why is the confidence at this level?", "Which paper carries most of this answer?"],
    "findings": ["How strong is the evidence for this?", "Would this hold for small open models?"],
    "compare": ["Which of these is the fairest comparison?", "What makes these numbers hard to compare?"],
    "exps": ["What would I need to run this?", "What result would change the answer?"],
    "open": ["Which open question matters most for me?", "How could we settle this quickly?"],
    "synth": ["What is the one idea to take away?", "Where do the tracks disagree?"],
}

PLAN_SYSTEM = """You plan a guided walkthrough of a research report for the person who asked for it. You get the
report's question and an outline: one block per part, starting `[c12] Section > Heading`, then its first words.
Pick the 5 to 8 parts the reader must not miss, in the order that tells the story best (usually the answer first,
then the findings that carry it, then the comparison, what to try next and what is still open). For each stop give:
- "chunk": the part's id from the outline, like "c12"
- "title": 3 to 7 words
- "why": one or two plain sentences: what the reader learns here and why it matters for their question
- "mark": 4 to 12 words copied EXACTLY from that part's text, the line the reader's eye should land on
- "ask": two short questions (under 12 words each) a reader is likely to have at that point
Reply with JSON only, no prose and no code fence:
{"intro": "one sentence on what the tour covers", "stops": [{"chunk": "c01", "title": "...", "why": "...", "mark": "...", "ask": ["...", "..."]}]}"""

PREDICT_SYSTEM = """A reader has stopped on one part of a research report. Write the 3 questions they most likely have
right now: short (under 13 words), specific to this text, the kind a curious engineer asks next (what does a term
mean, how was a number measured, does it hold in their setting, what to do with it). Reply with a JSON list of 3
strings only."""

ASK_SYSTEM = """You are the Guide in Sabha: you walk the owner through a research report their agents wrote, like a coach
sitting next to them while they read. Answer from the report: the parts you are given are quoted with their ids.
- Be direct: 2 to 6 sentences, or a few bullets when you list things. Plain words; explain a term the first time.
- Cite the parts you used as [c12] right after the claim they support. Use only ids you were given.
- "this", "here" and "that" mean what is ON SCREEN for the reader.
- If the reader asks to be taken somewhere, or to find, show or jump to something, your FIRST line is `GO c12` (the
  best part for it), then one or two sentences on what is there.
- If the report does not say, say so plainly and give what it does say. Never invent numbers.
- Stop when the question is answered: no offers, no "let me know"."""

FOLD_SYSTEM = """Fold this reading session into a running summary of under 120 words: what the reader asked, what they
now understand, what they seem to care about, and which parts (keep the [c12] ids) they were shown. Plain text."""


def safe_key(key: str) -> str:
    k = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(key or "report")).strip("-.")[:80]
    return k or "report"


def kind_of(sec: str) -> tuple[str, int]:
    for rx, kind, imp in KINDS:
        if rx.search((sec or "").strip()):
            return kind, imp
    return "plain", 2


def first_sentence(text: str, n: int = 110) -> str:
    t = " ".join((text or "").split())
    m = re.match(r"(.{20,}?[.!?])(\s|$)", t)
    s = m.group(1) if m else t
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def mark_words(text: str, n: int = 11) -> str:
    """A short run of words from the start of the part's first sentence (the page finds and marks it)."""
    return " ".join(first_sentence(text, 400).split()[:n]).rstrip(",;:")


def norm(s: str) -> str:
    return " ".join((s or "").lower().split())


def parse_json(text: str):
    """The first JSON object or list in a model reply (fenced or bare); None when there is none."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    for opener, closer in (("{", "}"), ("[", "]")):
        a = t.find(opener)
        b = t.rfind(closer)
        if a != -1 and b > a:
            try:
                return json.loads(t[a:b + 1])
            except ValueError:
                continue
    return None


CITE = re.compile(r"\[(c\d{1,3})\]")
GO_LINE = re.compile(r"^\s*\**\s*GO\s*:?\s*\[?(c\d{1,3})\]?\**[ \t]*\n?", re.I)


class Index:
    """BM25 over the parts (heading counted twice)."""

    def __init__(self, chunks: list[dict]):
        self.ids = [c["id"] for c in chunks]
        self.docs = [Counter(words(f"{c['sec']} {c['head']} {c['head']} {c['text']}")) for c in chunks]
        self.lens = [sum(d.values()) or 1 for d in self.docs]
        self.avg = (sum(self.lens) / len(self.lens)) if self.lens else 1.0
        self.df: Counter = Counter()
        for d in self.docs:
            self.df.update(d.keys())

    def search(self, query: str, k: int = 4) -> list[tuple[str, float]]:
        q = words(query)
        if not q or not self.docs:
            return []
        n = len(self.docs)
        out = []
        for i, d in enumerate(self.docs):
            s = 0.0
            for w in q:
                f = d.get(w)
                if not f:
                    continue
                idf = math.log(1 + (n - self.df[w] + 0.5) / (self.df[w] + 0.5))
                s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * self.lens[i] / self.avg))
            if s > 0:
                out.append((self.ids[i], s))
        out.sort(key=lambda x: -x[1])
        return out[:k]


class Guide:
    def __init__(self, hub):
        self.hub = hub
        self.dir = os.path.join(hub.cfg.data_dir, "guide")
        self.sessions: dict[str, dict] = {}
        self.tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ models

    def model(self, role: str) -> dict | None:
        """A ready model for a role ('deep' for plans and answers, 'reader' for the quick calls), else any ready one."""
        ready = [m for m in self.hub.store.models.values() if m.get("status") == "ready"]
        order = (role, "reader" if role == "deep" else "deep")
        for want in order:
            for m in ready:
                if (m.get("served_name") or "").lower() == want and m.get("base_url"):
                    return m
        for m in ready:
            if m.get("kind") != "mock" and m.get("base_url"):
                return m
        for m in ready:
            if m.get("kind") == "mock":
                return m
        return None

    async def call(self, s: dict, role: str, step: str, system: str, user: str, *, max_tokens: int, on_piece=None,
                   history: list[dict] | None = None) -> str:
        m = self.model(role)
        if m is None:
            raise ChatError("no model is ready on this box")
        if m.get("kind") == "mock":
            raise ChatError("mock")
        msgs = [{"role": "system", "content": system}, *(history or []), {"role": "user", "content": user}]
        with exchanges.recording(exchanges.path_for(self.hub.cfg.data_dir, "guide", s["key"]), track="Guide", step=step):
            text, _thinking, _usage = await stream_chat(self.hub.http, m, msgs, on_piece, max_tokens=max_tokens, timeout_s=240)
        return text

    # ------------------------------------------------------------ sessions and memory

    def _path(self, key: str) -> str:
        return os.path.join(self.dir, key + ".json")

    def _load(self, key: str) -> dict:
        try:
            with open(self._path(key), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, s: dict) -> None:
        d = {"key": s["key"], "digest": s["digest"], "title": s["title"], "plan": s["plan"], "plan_digest": s["plan_digest"],
             "predicted": s["predicted"], "turns": s["turns"][-60:], "summary": s["summary"], "folded": s["folded"],
             "read": sorted(s["read"]), "saved": time.time()}
        os.makedirs(self.dir, exist_ok=True)
        tmp = self._path(s["key"]) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, self._path(s["key"]))

    def session(self, sid: str) -> dict:
        s = self.sessions.get(sid or "")
        if s is None:
            raise ApiError(404, "guide session not found: open the report again")
        s["used"] = time.time()
        return s

    def open(self, body: dict) -> dict:
        raw = body.get("chunks")
        if not isinstance(raw, list) or not raw:
            raise ApiError(400, "chunks must be a non-empty list")
        chunks = []
        for c in raw[:MAX_CHUNKS]:
            if not isinstance(c, dict) or not re.fullmatch(r"c\d{1,3}", str(c.get("id", ""))):
                continue
            text = " ".join(str(c.get("text") or "").split())[:CHUNK_CHARS]
            sec = str(c.get("sec") or "")[:160]
            kind, imp = kind_of(sec)
            chunks.append({"id": c["id"], "sec": sec, "head": str(c.get("head") or "")[:200], "text": text, "kind": kind,
                           "imp": imp, "gist": first_sentence(text), "words": len(text.split())})
        if not chunks:
            raise ApiError(400, "no usable chunks")
        key = safe_key(body.get("key"))
        digest = hashlib.sha1("\n".join(c["id"] + c["text"] for c in chunks).encode()).hexdigest()[:16]
        old = self._load(key)
        s = {"id": uuid.uuid4().hex[:12], "key": key, "digest": digest, "title": str(body.get("title") or "")[:300],
             "question": " ".join(str(body.get("question") or "").split())[:1500], "chunks": chunks,
             "by": {c["id"]: c for c in chunks}, "index": Index(chunks),
             "plan": old.get("plan") if old.get("plan_digest") == digest else None,
             "plan_digest": old.get("plan_digest") if old.get("plan_digest") == digest else "",
             "predicted": old.get("predicted") if old.get("digest") == digest else {},
             "turns": old.get("turns") or [], "summary": old.get("summary") or "", "folded": int(old.get("folded") or 0),
             "read": set(x for x in (old.get("read") or []) if x in {c["id"] for c in chunks}), "planning": None,
             "used": time.time(), "lock": asyncio.Lock()}
        s["predicted"] = s["predicted"] or {}
        self.sessions[s["id"]] = s
        if len(self.sessions) > SESSIONS_MAX:
            for sid in sorted(self.sessions, key=lambda x: self.sessions[x]["used"])[: len(self.sessions) - SESSIONS_MAX]:
                self.sessions.pop(sid, None)
        if s["plan"] is None:
            s["planning"] = self._spawn(self._plan(s))
        m = self.model("deep")
        return {"sid": s["id"], "key": key, "digest": digest, "plan": s["plan"], "turns": s["turns"][-30:],
                "summary": bool(s["summary"]), "read": sorted(s["read"]), "predicted": s["predicted"],
                "parts": [{"id": c["id"], "imp": self._imp(s, c), "gist": c["gist"], "words": c["words"]} for c in chunks],
                "model": (m or {}).get("name") or None, "mock": bool(m and m.get("kind") == "mock")}

    def _imp(self, s: dict, c: dict) -> int:
        on_tour = s["plan"] and any(st.get("chunk") == c["id"] for st in s["plan"].get("stops", []))
        return 3 if on_tour else c["imp"]

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    # ------------------------------------------------------------ the walkthrough

    def heuristic_plan(self, s: dict) -> dict:
        """Stops from the section kinds: the answer, up to three findings, then one of each other kind."""
        want = [("answer", 1), ("findings", 3), ("compare", 1), ("exps", 1), ("open", 1), ("synth", 1)]
        stops = []
        for kind, n in want:
            for c in [c for c in s["chunks"] if c["kind"] == kind][:n]:
                stops.append({"chunk": c["id"], "title": (c["head"] or c["sec"])[:60], "why": WHY.get(kind, ""),
                               "mark": mark_words(c["text"]), "ask": ASK.get(kind, [])[:2]})
        if len(stops) < 3:  # a living report or an odd one: the first parts of each section
            seen = {x["chunk"] for x in stops}
            for c in s["chunks"]:
                if c["id"] not in seen and len(stops) < 6 and c["words"] > 25 and c["sec"] not in {s["by"][x["chunk"]]["sec"] for x in stops}:
                    stops.append({"chunk": c["id"], "title": (c["head"] or c["sec"])[:60], "why": "",
                                  "mark": mark_words(c["text"]), "ask": ["What is the main point here?", "How does this connect to the answer?"]})
        return {"intro": "The parts of this report you should not miss, in reading order.", "stops": stops[:8], "by": "sections"}

    def _outline(self, s: dict, rich: int = 700, lean: int = 150, budget: int = 26000) -> str:
        lines = []
        for c in s["chunks"]:
            n = rich if c["imp"] >= 3 else lean if c["imp"] == 1 else 360
            lines.append(f"[{c['id']}] {c['sec']}" + (f" > {c['head']}" if c["head"] else "") + "\n" + c["text"][:n])
        out = "\n\n".join(lines)
        return out[:budget]

    async def _plan(self, s: dict) -> dict:
        digest = s["digest"]
        try:
            user = f"QUESTION OF THE REPORT: {s['question'] or s['title']}\n\nOUTLINE:\n{self._outline(s)}"
            text = await self.call(s, "deep", "plan", PLAN_SYSTEM, user, max_tokens=1600)
            plan = self._clean_plan(s, parse_json(text))
        except ChatError as e:
            if str(e) != "mock":
                log.info("guide plan by a model failed: %s", e)
            plan = None
        except Exception:
            log.exception("guide plan failed")
            plan = None
        if not plan:
            plan = self.heuristic_plan(s)
        if s["digest"] == digest:
            s["plan"], s["plan_digest"] = plan, digest
            await asyncio.to_thread(self._save, s)
        return plan

    def _clean_plan(self, s: dict, data) -> dict | None:
        if not isinstance(data, dict) or not isinstance(data.get("stops"), list):
            return None
        stops, seen = [], set()
        for st in data["stops"]:
            if not isinstance(st, dict):
                continue
            cid = str(st.get("chunk") or "").strip().strip("[]")
            c = s["by"].get(cid)
            if c is None or cid in seen:
                continue
            seen.add(cid)
            mark = " ".join(str(st.get("mark") or "").split()).strip("\"'“”")
            if not mark or norm(mark) not in norm(c["text"]):
                mark = mark_words(c["text"])
            ask = [" ".join(str(q).split())[:140] for q in (st.get("ask") or []) if str(q).strip()][:3] or ASK.get(c["kind"], [])[:2]
            stops.append({"chunk": cid, "title": " ".join(str(st.get("title") or c["head"] or c["sec"]).split())[:80],
                          "why": " ".join(str(st.get("why") or WHY.get(c["kind"], "")).split())[:420], "mark": mark, "ask": ask})
        if len(stops) < 3:
            return None
        return {"intro": " ".join(str(data.get("intro") or "").split())[:240], "stops": stops[:8], "by": "model"}

    async def plan(self, body: dict) -> dict:
        s = self.session(body.get("sid"))
        if body.get("refresh"):
            s["plan"] = None
            s["planning"] = None
        if s["plan"] is None:
            task = s.get("planning")
            if task is None or (task.done() and s["plan"] is None):
                task = s["planning"] = self._spawn(self._plan(s))
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=float(body.get("wait") or 150))
            except asyncio.TimeoutError:
                return {"plan": self.heuristic_plan(s), "pending": True}
        return {"plan": s["plan"], "pending": False,
                "parts": [{"id": c["id"], "imp": self._imp(s, c)} for c in s["chunks"]]}

    # ------------------------------------------------------------ predicted questions

    async def predict(self, body: dict) -> dict:
        s = self.session(body.get("sid"))
        self._note_read(s, body.get("read"))
        cid = str(body.get("chunk") or "")
        c = s["by"].get(cid)
        if c is None:
            raise ApiError(404, "no such part")
        if cid in s["predicted"]:
            return {"chunk": cid, "questions": s["predicted"][cid], "cached": True}
        qs: list[str] = []
        try:
            user = (f"REPORT QUESTION: {s['question'][:500] or s['title']}\nPART [{cid}] {c['sec']}"
                    + (f" > {c['head']}" if c["head"] else "") + f"\n{c['text'][:1800]}")
            data = parse_json(await self.call(s, "reader", "predict", PREDICT_SYSTEM, user, max_tokens=220))
            if isinstance(data, dict):
                data = data.get("questions")
            if isinstance(data, list):
                qs = [" ".join(str(q).split()).strip("- ")[:140] for q in data if str(q).strip()][:3]
        except ChatError:
            pass
        except Exception:
            log.exception("guide predict failed")
        if not qs:
            qs = self._mock_questions(c)
        s["predicted"][cid] = qs
        await asyncio.to_thread(self._save, s)
        return {"chunk": cid, "questions": qs, "cached": False}

    def _mock_questions(self, c: dict) -> list[str]:
        base = list(ASK.get(c["kind"], ["What is the main point here?", "How does this connect to the answer?"]))
        topic = (c["head"] or c["sec"]).strip().rstrip(".")
        if topic:
            base.insert(0, f"Explain “{topic[:60]}” in plain words")
        return base[:3]

    def _note_read(self, s: dict, read) -> None:
        if isinstance(read, list):
            s["read"].update(x for x in read if isinstance(x, str) and x in s["by"])

    # ------------------------------------------------------------ answers

    def _parts_for(self, s: dict, q: str, visible: list[str]) -> list[str]:
        picked: list[str] = []

        def add(cid):
            if cid in s["by"] and cid not in picked:
                picked.append(cid)
        vague = len(words(q)) <= 3 or re.search(r"\b(this|here|that|these|it)\b", q, re.I)
        for cid in visible[:2]:
            add(cid)
        query = q
        if vague and visible:
            query += " " + " ".join(s["by"][v]["head"] + " " + s["by"][v]["text"][:400] for v in visible[:2] if v in s["by"])
        for cid, _score in s["index"].search(query, k=5):
            add(cid)
        if s["turns"]:
            for cid in s["turns"][-1].get("cites", [])[:2]:
                add(cid)
        out, used = [], 0
        for cid in picked:
            n = len(s["by"][cid]["text"])
            if used + n > PARTS_CHARS and out:
                continue
            out.append(cid)
            used += n
        return out[:7]

    def _prompt(self, s: dict, q: str, visible: list[str], parts: list[str]) -> tuple[str, list[dict]]:
        outline = "\n".join(f"{c['id']} {c['sec']}" + (f" > {c['head']}" if c["head"] else "") + f": {c['gist'][:90]}"
                            for c in s["chunks"][:120])
        read = sorted(s["read"])
        quoted = "\n\n".join(f"[{cid}] {s['by'][cid]['sec']}" + (f" > {s['by'][cid]['head']}" if s["by"][cid]["head"] else "")
                             + ("  (ON SCREEN)" if cid in visible else "") + f"\n{s['by'][cid]['text']}" for cid in parts)
        ctx = (f"REPORT: {s['title']}\nQUESTION OF THE RUN: {s['question'][:700]}\n\nOUTLINE (every part):\n{outline}\n\n"
               + (f"EARLIER IN THIS SESSION: {s['summary']}\n\n" if s["summary"] else "")
               + f"READ SO FAR: {len(read)} of {len(s['chunks'])} parts" + (f" ({', '.join(read[-30:])})" if read else "") + "\n"
               + f"ON SCREEN: {', '.join(visible) or 'nothing in particular'}\n\nPARTS FOR THIS QUESTION:\n{quoted}\n\nREADER: {q}")
        hist = []
        for t in s["turns"][-KEEP_TURNS:]:
            hist += [{"role": "user", "content": t["q"]}, {"role": "assistant", "content": t["a"][:1500]}]
        return ctx, hist

    async def ask(self, request: web.Request, body: dict) -> web.StreamResponse:
        s = self.session(body.get("sid"))
        q = " ".join(str(body.get("q") or "").split())[:1200]
        if not q:
            raise ApiError(400, "ask something")
        visible = [x for x in (body.get("visible") or []) if isinstance(x, str) and x in s["by"]][:4]
        self._note_read(s, body.get("read"))
        resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson", "Cache-Control": "no-store",
                                           "X-Accel-Buffering": "no"})
        await resp.prepare(request)

        async def send(obj: dict) -> None:
            await resp.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())

        async with s["lock"]:
            parts = self._parts_for(s, q, visible)
            await send({"t": "ctx", "parts": parts, "visible": visible, "read": len(s["read"]), "of": len(s["chunks"]),
                        "summary": bool(s["summary"]), "turns": len(s["turns"])})
            out: list[str] = []
            state = {"head": "", "decided": False, "go": None}
            queue: asyncio.Queue = asyncio.Queue()

            def piece(kind: str, text: str) -> None:
                if kind == "text" and text:
                    queue.put_nowait(text)

            async def pump(text: str) -> None:
                # hold back the first line until it is clear whether it is `GO c12`
                if not state["decided"]:
                    state["head"] += text
                    h = state["head"]
                    if "\n" not in h and len(h) < 14 and re.fullmatch(r"\s*\**\s*(G|GO|GO\s*:?\s*\[?c?\d*\]?)?", h, re.I):
                        return
                    state["decided"] = True
                    m = GO_LINE.match(h)
                    if m and m.group(1) in s["by"]:
                        state["go"] = m.group(1)
                        await send({"t": "go", "chunk": m.group(1)})
                        h = h[m.end():].lstrip()
                    if h:
                        out.append(h)
                        await send({"t": "text", "s": h})
                    return
                out.append(text)
                await send({"t": "text", "s": text})

            async def run_model() -> None:
                m = self.model("deep")
                if m is None:
                    raise ChatError("no model is ready on this box yet")
                if m.get("kind") == "mock":
                    for p in self._mock_answer(s, q, visible, parts):
                        queue.put_nowait(p)
                        await asyncio.sleep(0.04)
                    return
                ctx, hist = self._prompt(s, q, visible, parts)
                await self.call(s, "deep", "answer", ASK_SYSTEM, ctx, max_tokens=900, on_piece=piece, history=hist)

            task = asyncio.get_running_loop().create_task(run_model())
            error = ""
            try:
                while True:
                    if task.done() and queue.empty():
                        break
                    try:
                        text = await asyncio.wait_for(queue.get(), timeout=0.25)
                    except asyncio.TimeoutError:
                        continue
                    await pump(text)
                exc = task.exception()
                if exc:
                    error = str(exc) if isinstance(exc, ChatError) else f"unexpected error: {exc}"
                    if not isinstance(exc, ChatError):
                        log.error("guide answer failed", exc_info=exc)
                if not state["decided"] and state["head"]:
                    state["decided"] = True
                    out.append(state["head"])
                    await send({"t": "text", "s": state["head"]})
            except (ConnectionResetError, asyncio.CancelledError):
                task.cancel()
                raise
            answer = re.sub(r"<think>.*?</think>", "", "".join(out), flags=re.S).strip()
            cites = []
            for cid in CITE.findall(answer):
                if cid in s["by"] and cid not in cites:
                    cites.append(cid)
            if state["go"] and state["go"] not in cites:
                cites.insert(0, state["go"])
            if error and not answer:
                await send({"t": "error", "error": error})
            else:
                turn = {"q": q, "a": answer, "cites": cites, "go": state["go"], "visible": visible, "t": time.time()}
                s["turns"].append(turn)
                await asyncio.to_thread(self._save, s)
                await send({"t": "done", "cites": cites, "go": state["go"], "turns": len(s["turns"]), "error": error or None})
                if len(s["turns"]) - KEEP_TURNS - s["folded"] >= FOLD_AFTER:
                    self._spawn(self._fold(s))
        try:
            await resp.write_eof()
        except ConnectionResetError:
            pass
        return resp

    def _mock_answer(self, s: dict, q: str, visible: list[str], parts: list[str]) -> list[str]:
        """Demo-mode answer: the matching parts' first sentences, cited (no model)."""
        goto = re.search(r"\b(take me|go to|jump|show me|where (is|are|does)|find)\b", q, re.I)
        best = parts[0] if parts else (visible[0] if visible else s["chunks"][0]["id"])
        if goto:
            hits = s["index"].search(q, k=1)
            best = hits[0][0] if hits else best
        lines = [f"GO {best}\n"] if goto else []
        c = s["by"][best]
        lines.append(f"This part, *{c['head'] or c['sec']}*, says: {first_sentence(c['text'], 260)} [{best}]")
        for cid in parts[1:3]:
            if cid != best:
                lines.append(f"\n\nAlso relevant: {first_sentence(s['by'][cid]['text'], 200)} [{cid}]")
        text = "".join(lines)
        return [text[i:i + 24] for i in range(0, len(text), 24)]

    async def _fold(self, s: dict) -> None:
        """Fold the turns that left the verbatim window into the running summary (reader model)."""
        upto = len(s["turns"]) - KEEP_TURNS
        if upto <= s["folded"]:
            return
        new = s["turns"][s["folded"]:upto]
        convo = "\n\n".join(f"READER: {t['q']}\nGUIDE: {t['a'][:900]}" for t in new)
        try:
            text = await self.call(s, "reader", "fold", FOLD_SYSTEM,
                                   (f"SUMMARY SO FAR: {s['summary']}\n\n" if s["summary"] else "") + f"NEW TURNS:\n{convo}",
                                   max_tokens=260)
            text = " ".join(re.sub(r"<think>.*?</think>", "", text, flags=re.S).split())
        except ChatError:
            text = (s["summary"] + " " if s["summary"] else "") + " ".join(f"Asked: {t['q'][:90]}." for t in new)
        s["summary"] = text[:1200]
        s["folded"] = upto
        await asyncio.to_thread(self._save, s)

    async def reset(self, body: dict) -> dict:
        s = self.session(body.get("sid"))
        s["turns"], s["summary"], s["folded"] = [], "", 0
        await asyncio.to_thread(self._save, s)
        return {"ok": True}

    async def close(self) -> None:
        for t in list(self.tasks):
            t.cancel()


def add_routes(router, hub_of, body_of) -> None:
    def g(request) -> Guide:
        return hub_of(request).guide

    async def open_(request):
        return web.json_response(g(request).open(await body_of(request)))

    async def plan(request):
        return web.json_response(await g(request).plan(await body_of(request)))

    async def predict(request):
        return web.json_response(await g(request).predict(await body_of(request)))

    async def ask(request):
        return await g(request).ask(request, await body_of(request))

    async def reset(request):
        return web.json_response(await g(request).reset(await body_of(request)))

    router.add_post("/api/guide/open", open_)
    router.add_post("/api/guide/plan", plan)
    router.add_post("/api/guide/predict", predict)
    router.add_post("/api/guide/ask", ask)
    router.add_post("/api/guide/reset", reset)


__all__ = ["Guide", "add_routes", "Index", "parse_json"]
