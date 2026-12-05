"""Specialists in the hub (PROTOCOL.md section 27): give Sabha a task, it hires the right model and comes back.

  GET  /api/specialists            the jobs (newest first) and the roster of specialists hired before
  POST /api/specialists            start one: {brief, texts?: [..] | "one per line", files?: [drive paths],
                                   column?: for a csv/xlsx file, output?: {kind, labels?, types?, note?}, title?,
                                   examples?: [{input, answer}] | "input => answer" lines (every trial is scored on them)}
  GET  /api/specialists/{id}       one job: its state and steps, the brief it wrote, the report, the first answers

The work itself is sabha/specialists.py (the orchestrator) and sabha/bay.py (the specialist on the bay GPU). One
job runs at a time, because there is one bay GPU; the others wait in line. Every step is also a `specialist` event
on the bus, so the app follows a job live.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import web

from .specialists import Job, OUTPUT_KINDS, roster_add, roster_load
from .util import ApiError, new_id

log = logging.getLogger("sabha.specialists")

AUDIO = {".wav", ".flac", ".mp3", ".ogg", ".m4a", ".opus", ".webm"}
IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
MAX_ITEMS = 5000


class Specialists:
    def __init__(self, hub):
        self.hub = hub
        self.home = Path(hub.cfg.data_dir) / "specialists"
        self.home.mkdir(parents=True, exist_ok=True)
        self.queue: list[str] = []
        self.running: str | None = None
        self.runner: asyncio.Task | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------ inputs

    def _drive_path(self, rel: str) -> Path:
        base = (Path(self.hub.cfg.data_dir) / "drive" / "files").resolve()
        p = (base / str(rel).lstrip("/")).resolve()
        if base not in p.parents and p != base:
            raise ApiError(400, f"{rel} is outside the drive")
        if not p.exists():
            raise ApiError(404, f"{rel} is not in the drive")
        return p

    def _items(self, body: dict) -> tuple[list[dict], str]:
        items, modality = [], "text"
        texts = body.get("texts")
        if isinstance(texts, str):
            texts = [t for t in texts.splitlines() if t.strip()]
        for i, t in enumerate(texts or []):
            items.append({"id": f"t{i + 1}", "text": str(t)})
        for rel in body.get("files") or []:
            p = self._drive_path(str(rel))
            files = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
            for f in files:
                ext = f.suffix.lower()
                if ext in AUDIO:
                    items.append({"id": f.stem, "audio": str(f)})
                    modality = "audio"
                elif ext in IMAGE:
                    items.append({"id": f.stem, "image": str(f)})
                    modality = "image"
                elif ext in (".csv", ".xlsx", ".xls", ".parquet", ".jsonl"):
                    items += self._table(f, str(body.get("column") or ""))
                elif ext in (".txt", ".md"):
                    for j, ln in enumerate(f.read_text("utf-8", "replace").splitlines()):
                        if ln.strip():
                            items.append({"id": f"{f.stem}:{j + 1}", "text": ln.strip()})
        if not items:
            raise ApiError(400, "give the task some inputs: texts (one per line) or files from the drive")
        if len(items) > MAX_ITEMS:
            raise ApiError(400, f"{len(items):,} inputs: a job takes at most {MAX_ITEMS:,} for now")
        return items, body.get("modality") or modality

    def _table(self, f: Path, column: str) -> list[dict]:
        import pandas as pd
        ext = f.suffix.lower()
        df = (pd.read_csv(f) if ext == ".csv" else pd.read_parquet(f) if ext == ".parquet"
              else pd.read_json(f, lines=True) if ext == ".jsonl" else pd.read_excel(f))
        if not column:
            texty = [c for c in df.columns if df[c].dtype == object]
            column = max(texty, key=lambda c: df[c].astype(str).str.len().mean()) if texty else str(df.columns[0])
        if column not in df.columns:
            raise ApiError(400, f"{f.name} has no column {column!r} (it has {', '.join(map(str, df.columns))})")
        return [{"id": f"{f.stem}:{i + 1}", "text": str(v)} for i, v in enumerate(df[column].head(MAX_ITEMS + 1).tolist())]

    # ------------------------------------------------------------ jobs

    def _brain(self) -> tuple[str, str, str]:
        from .models import api_key
        m = self.hub.router.fleet_model("deep") or self.hub.nirmana._model_for("deep")
        if not m or not m.get("base_url"):
            raise ApiError(409, "the deep model is not served yet: the orchestrator needs it")
        return str(m["base_url"]).rstrip("/"), str(m.get("served_name") or m.get("name")), api_key(m) or "sabha"

    def start(self, body: dict) -> dict:
        brief = " ".join(str(body.get("brief") or "").split())
        if len(brief) < 8:
            raise ApiError(400, "say what the task is (brief)")
        items, modality = self._items(body)
        out = body.get("output") if isinstance(body.get("output"), dict) else {}
        if out and out.get("kind") not in OUTPUT_KINDS:
            raise ApiError(400, f"output.kind is one of {', '.join(OUTPUT_KINDS)}")
        self._brain()  # fail now, not in the queue
        jid = new_id("sp")
        d = self.home / jid
        d.mkdir(parents=True, exist_ok=True)
        examples = []
        raw_ex = body.get("examples") or []
        if isinstance(raw_ex, str):  # "input => answer", one per line
            raw_ex = [dict(zip(("input", "answer"), (y.strip() for y in ln.split("=>", 1)))) for ln in raw_ex.splitlines() if "=>" in ln]
        for i, e in enumerate(raw_ex[:8]):
            if isinstance(e, dict) and str(e.get("input") or "").strip() and e.get("answer") not in (None, ""):
                examples.append({"id": f"e{i + 1}", "text": str(e["input"]), "truth": e["answer"]})
        req = {"id": jid, "title": str(body.get("title") or brief[:70]), "brief": brief, "modality": modality, "output": out,
               "items": items, "examples": examples, "created": time.time()}
        (d / "request.json").write_text(json.dumps(req, ensure_ascii=False), "utf-8")
        (d / "job.json").write_text(json.dumps({"id": jid, "title": req["title"], "brief": brief, "status": "queued", "steps": [],
                                                "created": req["created"], "n": len(items)}, ensure_ascii=False), "utf-8")
        self.queue.append(jid)
        self._emit({"id": jid, "status": "queued", "title": req["title"]})
        try:
            self.loop = asyncio.get_running_loop()
            self._kick()
        except RuntimeError:  # called from a worker thread (a Talk tool): start the runner on the hub's loop
            if self.loop is None:
                raise ApiError(503, "the hub is still starting: try again in a moment") from None
            self.loop.call_soon_threadsafe(self._kick)
        return {"id": jid, "status": "queued", "n": len(items), "position": len(self.queue) - (0 if self.running else 1)}

    def _kick(self) -> None:
        if self.runner is None or self.runner.done():
            self.runner = asyncio.get_running_loop().create_task(self._run_queue())

    def _emit(self, data: dict) -> None:
        try:
            self.hub.bus.emit("specialist", data, ephemeral=True)
        except Exception:  # noqa: BLE001
            log.exception("specialist event")

    async def _run_queue(self) -> None:
        while self.queue:
            jid = self.queue.pop(0)
            self.running = jid
            try:
                await asyncio.to_thread(self._run_one, jid)
            except Exception:  # noqa: BLE001
                log.exception("specialist job %s", jid)
            finally:
                self.running = None

    def _run_one(self, jid: str) -> None:
        req = json.loads((self.home / jid / "request.json").read_text("utf-8"))
        url, model, key = self._brain()
        loop = self.loop

        def on_step(job, text, data):
            ev = {"id": job.id, "status": job.state.get("status"), "title": job.state.get("title"), "text": text,
                  "hired": (job.state.get("hired") or {}).get("hf")}
            if loop:
                loop.call_soon_threadsafe(self._emit, ev)
        job = Job(req, self.home, url, model, on_step=on_step, brain_key=key)
        job.state["n"] = len(req["items"])
        job.run()
        roster_add(self.home, job)

    def summary(self, st: dict) -> dict:
        h = st.get("hired") or {}
        return {"id": st.get("id"), "title": st.get("title"), "status": st.get("status"), "created": st.get("created"),
                "updated": st.get("updated"), "n": st.get("n"), "hired": h.get("hf"), "engine": h.get("engine"),
                "summary": (st.get("review") or {}).get("summary"), "last": (st.get("steps") or [{}])[-1].get("text") if st.get("steps") else ""}

    def listing(self) -> dict:
        jobs = []
        for p in self.home.glob("*/job.json"):
            try:
                jobs.append(self.summary(json.loads(p.read_text("utf-8"))))
            except (OSError, ValueError):
                continue
        jobs.sort(key=lambda j: -float(j.get("created") or 0))
        return {"jobs": jobs[:100], "running": self.running, "queue": list(self.queue), "roster": roster_load(self.home)[-30:]}

    def recover(self) -> None:
        """Mark jobs interrupted by a hub restart so they never stay stuck in 'queued'/'trial' forever."""
        active_states = {"queued", "starting", "searching", "reading", "choosing", "briefing", "trial", "reviewing"}
        for p in self.home.glob("*/job.json"):
            try:
                st = json.loads(p.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if st.get("status") in active_states:
                st["status"] = "failed"
                st.setdefault("steps", []).append({"t": time.time(), "text": "interrupted by hub restart"})
                st["updated"] = time.time()
                p.write_text(json.dumps(st, ensure_ascii=False, indent=1), "utf-8")

    def delete(self, jid: str) -> dict:
        import shutil
        d = self.home / jid
        if not (d / "job.json").exists() or "/" in jid or ".." in jid:
            raise ApiError(404, "no such specialist job")
        if self.running == jid:
            raise ApiError(409, "this specialist job is currently running")
        if jid in self.queue:
            self.queue.remove(jid)
        shutil.rmtree(d, ignore_errors=True)
        return {"ok": True, "id": jid}

    def export_jsonl(self, jid: str) -> tuple[str, bytes]:
        d = self.home / jid
        if not (d / "job.json").exists() or "/" in jid or ".." in jid:
            raise ApiError(404, "no such specialist job")
        p = d / "outputs.jsonl"
        if not p.exists():
            raise ApiError(404, "no outputs yet for this specialist job")
        return f"specialist_{jid}.jsonl", p.read_bytes()

    def get(self, jid: str) -> dict:
        d = self.home / jid
        if not (d / "job.json").exists() or "/" in jid or ".." in jid:
            raise ApiError(404, "no such specialist job")
        st = json.loads((d / "job.json").read_text("utf-8"))
        read = lambda n: (d / n).read_text("utf-8") if (d / n).exists() else ""  # noqa: E731
        answers = []
        if (d / "outputs.jsonl").exists():
            with open(d / "outputs.jsonl", encoding="utf-8") as f:
                for i, ln in enumerate(f):
                    if i >= 200:
                        break
                    answers.append(json.loads(ln))
        inputs = {}
        if (d / "inputs.jsonl").exists():
            with open(d / "inputs.jsonl", encoding="utf-8") as f:
                for i, ln in enumerate(f):
                    if i >= 200:
                        break
                    x = json.loads(ln)
                    inputs[x["id"]] = x.get("text") or Path(x.get("audio") or x.get("image") or "").name
        for a in answers:
            a["input"] = str(inputs.get(a["id"], ""))[:600]
        return {"job": st, "brief_md": read("brief.md"), "report_md": read("report.md"), "answers": answers}


def add_routes(router, hub_of, body_of) -> None:
    def sp(request) -> Specialists:
        return hub_of(request).specialists

    async def listing(request):
        return web.json_response(sp(request).listing())

    async def start(request):
        body = await body_of(request)
        return web.json_response(await asyncio.to_thread(sp(request).start, body), status=201)

    async def one(request):
        return web.json_response(sp(request).get(request.match_info["id"]))

    async def remove(request):
        return web.json_response(sp(request).delete(request.match_info["id"]))

    async def export(request):
        name, blob = await asyncio.to_thread(sp(request).export_jsonl, request.match_info["id"])
        return web.Response(body=blob, content_type="application/x-ndjson",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    router.add_get("/api/specialists", listing)
    router.add_post("/api/specialists", start)
    router.add_get("/api/specialists/{id}", one)
    router.add_delete("/api/specialists/{id}", remove)
    router.add_get("/api/specialists/{id}/export", export)
