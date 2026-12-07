"""Provision: agents add the models a job needs, and the hub checks each one works before anyone relies on it
(PROTOCOL.md section 26).

Two kinds of model:

  llm   A language model served by vLLM next to the others. The hub sizes it (sabha/catalog.py), looks for a GPU
        with room both in the layout and in real memory (the voice models and other processes use GPU memory the
        layout does not count), loads it (Nirmana.load: the box supervisor starts the server), waits for the
        server, then probes it: a fixed sum, plus the agent's own probe ("expect" must appear in the answer). A
        model that fails to start or answers wrong is removed again, so its GPU memory comes back, and the record
        says why with the end of the server log. A start that fails is tried once more with a smaller context.
        No room is an answer, not a failure: the hub never removes the owner's models to make room. A model an
        agent added leaves by itself after KEEP_IDLE_S without use.

  tool  A small Hugging Face model for one task: financial sentiment, embeddings, named entities, zero-shot
        labels, summaries, OCR. The hub downloads it and runs it once on a sample input in a separate process
        (python -m sabha.modeltools selftest); only a model that passed can be run (`models run` runs it in the
        agent's own process, over a table column or a few texts).

Records live in <data>/provision/models.json. Agents use the `models` command (sabha/modeltools.py) with a token
that opens only /api/provision (agent_token); the app shows the records on the Nirmana page.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from aiohttp import web

from . import catalog
from .research_run import read_boot
from .talk import ChatError, stream_chat, strip_think
from .util import ApiError, new_id, now

log = logging.getLogger("sabha.provision")

APP = Path(__file__).resolve().parent.parent
HF_ID = re.compile(r"[A-Za-z0-9][\w.\-]*/[\w.\-]+")
FINAL = ("ready", "failed", "no_room", "removed")
TOOL_TASKS = {
    "text-classification", "token-classification", "zero-shot-classification", "feature-extraction", "sentence-similarity",
    "summarization", "translation", "text2text-generation", "question-answering", "table-question-answering", "fill-mask",
    "image-to-text", "image-classification", "object-detection", "automatic-speech-recognition", "document-question-answering",
}
TOOL_MAX_GIB = 3.0
TOOL_TEST_S = 900
LLM_WAIT_S = 1800
KEEP_IDLE_S = 4 * 3600
PROBE = {"prompt": "What is 17 times 23? Reply with the number only.", "expect": "391"}
# a server that shows one of these for FATAL_S is not going to start by itself (the supervisor would retry forever)
FATAL = re.compile(r"value_error|ValueError|pydantic|NotImplementedError|not supported|does not support|Unrecognized|"
                   r"out of memory|CUDA error", re.I)
FATAL_S = 120
NO_THINK = {"chat_template_kwargs": {"enable_thinking": False}}


def agent_token(token: str) -> str:
    """The token agents get: it opens /api/provision and nothing else (sabha/server.py checks it)."""
    return hmac.new(token.encode(), b"sabha-agents", hashlib.sha256).hexdigest()[:32]


def hf_cache_dir(hf: str) -> Path:
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    return home / "hub" / ("models--" + hf.replace("/", "--"))


class Provisioner:
    def __init__(self, hub):
        self.hub = hub
        self.home = Path(hub.cfg.data_dir) / "provision"
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = self.home / "models.json"
        self.recs: dict[str, dict] = {}
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        for r in (data.get("models") or []) if isinstance(data, dict) else []:
            if isinstance(r, dict) and r.get("id"):
                self.recs[r["id"]] = r
        self.lock = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()
        self.reaper: asyncio.Task | None = None

    # ------------------------------------------------------------ records

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"models": list(self.recs.values())}, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, self.path)

    def _step(self, rec: dict, text: str, status: str | None = None) -> None:
        if status:
            rec["status"] = status
        if text:
            rec.setdefault("steps", []).append({"t": now(), "text": str(text)[:400]})
            del rec["steps"][:-40]
        rec["updated"] = now()
        self._save()
        self.hub.bus.emit("provision", {"model": rec}, ephemeral=True)
        if status in FINAL and rec.get("mission") and getattr(self.hub, "team", None) is not None:
            try:  # a team lead that asked for this model hears how it ended (sabha/team.py)
                self.hub.team.model_settled(rec)
            except Exception:  # noqa: BLE001
                log.exception("team hook")

    def _spawn(self, coro) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    def get(self, pid: str) -> dict:
        rec = self.recs.get(pid)
        if rec is None:
            raise ApiError(404, "no such provisioned model")
        return rec

    def served(self) -> list[dict]:
        """The language models the box serves now, by role, with their state."""
        nm = self.hub.nirmana
        steps = {s.get("id"): s for s in read_boot(self.hub.cfg.data_dir).get("steps") or []}
        out = []
        for s in nm._layout().get("servers") or []:
            if not isinstance(s, dict):
                continue
            role = str(s.get("role"))
            st = steps.get("model:" + role) or {}
            out.append({"role": role, "label": s.get("label") or s.get("hf"), "hf": s.get("hf"), "gpus": s.get("gpus") or [],
                        "status": st.get("status") or ("ready" if self.hub.cfg.demo else "pending"),
                        "added_by_agent": any(r.get("role") == role and r.get("status") not in ("removed",) for r in self.recs.values())})
        return out

    def listing(self) -> dict:
        recs = sorted(self.recs.values(), key=lambda r: -float(r.get("created") or 0))
        return {"models": recs, "served": self.served(), "keep_idle_s": KEEP_IDLE_S}

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        changed = False
        for rec in self.recs.values():
            if rec.get("status") in FINAL:
                continue
            if rec.get("kind") == "llm" and rec.get("role"):  # the server may still be starting: keep waiting for it
                self._step(rec, "the hub restarted: waiting for the server again")
                self._spawn(self._finish_llm(rec, tries=int(rec.get("tries") or 1)))
            else:
                rec.update(status="failed", error="the hub restarted while this was being set up: add it again")
                changed = True
        if changed:
            self._save()
        self.reaper = asyncio.get_running_loop().create_task(self._reap())

    async def close(self) -> None:
        for t in list(self.tasks) + ([self.reaper] if self.reaper else []):
            t.cancel()

    async def _reap(self) -> None:
        """Agents' language models leave after KEEP_IDLE_S without a request, so they do not hold a GPU forever."""
        while True:
            await asyncio.sleep(300)
            for rec in list(self.recs.values()):
                if rec.get("kind") == "llm" and rec.get("status") == "ready" and \
                        now() - float(rec.get("last_used") or rec.get("updated") or 0) > KEEP_IDLE_S:
                    try:
                        await self._unload(rec, f"removed after {KEEP_IDLE_S // 3600} hours without use")
                    except Exception:  # noqa: BLE001
                        log.exception("reaping %s", rec["id"])

    # ------------------------------------------------------------ requests

    def request(self, body: dict) -> dict:
        hf = str(body.get("hf") or "").strip().strip("/")
        if hf.startswith("https://huggingface.co/"):
            hf = hf[len("https://huggingface.co/"):].strip("/")
        if not HF_ID.fullmatch(hf):
            raise ApiError(400, "a model id looks like owner/name, for example ProsusAI/finbert")
        kind = str(body.get("kind") or "")
        if kind not in ("", "llm", "tool"):
            raise ApiError(400, "kind is llm (a language model served by vLLM) or tool (a small task model)")
        for r in self.recs.values():  # the same model again: hand back the one that works or is on its way
            if r.get("hf") == hf and r.get("status") not in ("failed", "no_room", "removed"):
                return r
        probe = body.get("probe") if isinstance(body.get("probe"), dict) else None
        if probe:
            probe = {"prompt": str(probe.get("prompt") or "")[:2000], "expect": str(probe.get("expect") or "")[:200]}
            if not probe["prompt"]:
                probe = None
        rec = {"id": new_id("pm"), "hf": hf, "kind": kind, "task": str(body.get("task") or "")[:40], "why": str(body.get("why") or "")[:500],
               "by": str(body.get("by") or "owner")[:80], "mission": str(body.get("mission") or "")[:40], "probe": probe, "ctx": int(body.get("ctx") or 0) or None,
               "status": "queued", "steps": [], "error": "", "test": None, "role": None, "label": hf.split("/")[-1],
               "created": now(), "updated": now(), "tries": 0, "last_used": None}
        self.recs[rec["id"]] = rec
        self._step(rec, f"asked for by {rec['by']}" + (f": {rec['why']}" if rec["why"] else ""))
        self._spawn(self._run(rec))
        return rec

    async def _run(self, rec: dict) -> None:
        try:
            if not rec["kind"]:
                rec["kind"] = await asyncio.to_thread(self._kind_of, rec)
                self._step(rec, f"a {'language model' if rec['kind'] == 'llm' else (rec.get('task') or 'task') + ' model'}")
            if rec["kind"] == "llm":
                await self._serve(rec)
            else:
                await self._tool(rec)
        except ApiError as e:
            self._fail(rec, e.message)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("provision %s", rec["id"])
            self._fail(rec, f"{type(e).__name__}: {e}")

    def _fail(self, rec: dict, why: str, status: str = "failed") -> None:
        rec["error"] = str(why)[:900]
        self._step(rec, ("no room: " if status == "no_room" else "failed: ") + str(why)[:300], status)

    def _info(self, hf: str) -> dict:
        return catalog._get(catalog.HF_API + f"models/{urllib.parse.quote(hf, safe='/')}?expand[]=pipeline_tag&expand[]=library_name"
                            "&expand[]=safetensors&expand[]=gated&expand[]=downloads&expand[]=usedStorage") or {}

    def _kind_of(self, rec: dict) -> str:
        info = self._info(rec["hf"])
        tag, lib = info.get("pipeline_tag") or "", info.get("library_name") or ""
        if not rec.get("task"):
            rec["task"] = tag
        if tag in catalog.LLM_TAGS and lib not in catalog.NOT_LLM_LIBS and tag != "text2text-generation":
            return "llm"
        return "tool"

    # ------------------------------------------------------------ llm

    def _real_free_mb(self) -> dict[int, float]:
        if self.hub.cfg.demo:  # demo telemetry is made up
            return {}
        tele =((getattr(self.hub.telemetry, "last_event", None) or {}).get("data") or {}).get("gpus") or []
        out = {}
        for i, g in enumerate(tele):
            if isinstance(g, dict) and g.get("mem_used_mb") is not None and g.get("mem_total_mb", g.get("mem_mb")):
                out[int(g.get("index", i))] = float(g.get("mem_total_mb", g.get("mem_mb"))) - float(g["mem_used_mb"])
        return out

    async def _serve(self, rec: dict) -> None:
        nm = self.hub.nirmana
        async with self.lock:  # one layout change at a time
            m = await asyncio.to_thread(catalog.lookup, rec["hf"])
            rec["label"], rec["weights_gib"] = m.get("label") or rec["label"], m.get("weights_gib")
            self._step(rec, f"{rec['label']}: {float(m.get('weights_gib') or 0):.1f} GB of weights", "sizing")
            gpus = nm._gpus()
            if not gpus:
                raise ApiError(409, "this box has no GPU to serve a model on")
            free = self._real_free_mb()
            options = [[g["index"]] for g in gpus] + ([[g["index"] for g in gpus]] if len(gpus) > 1 else [])
            best, whys = None, []
            for use in options:
                try:
                    p = await asyncio.to_thread(nm.plan, {"hf": rec["hf"], "gpus": use, "ctx": rec.get("ctx") or 16384})
                except ApiError as e:
                    whys.append(e.message)
                    continue
                where = f"GPU {','.join(map(str, use))}"
                if p["fits"] == "no":
                    whys.append(p["why"] if str(p["why"]).startswith("GPU") else f"{where}: {p['why']}")
                    continue
                need = {g["index"]: float(p.get("util") or 0.9) * g["mem_mb"] for g in gpus if g["index"] in use}
                short = [i for i in use if i in free and free[i] < need[i] - 256]
                if short:  # the layout has room, the GPU does not (voice models, a stray process)
                    whys.append(f"{where}: the layout has room but only {free[short[0]] / 1024:.1f} GB is really free "
                                f"(it needs {need[short[0]] / 1024:.1f} GB; voice models and other processes use the rest)")
                    continue
                rank = (p["fits"] == "yes", float(p.get("share") or 0), -len(use))
                if best is None or rank > best[0]:
                    best = (rank, use, p)
            if best is None:
                self._fail(rec, "no GPU has room for it. " + "; ".join(whys) + ". The hub does not remove the owner's models "
                           "to make room: pick a smaller model (`models find`), or ask the owner to free a GPU.", "no_room")
                return
            _, use, p = best
            ctx = min(int(p.get("ctx_fit") or p.get("ctx") or 16384), int(rec.get("ctx") or 16384))
            r = nm.load({"hf": rec["hf"], "gpus": use, "ctx": ctx, "extra": True})
            rec.update(role=r["role"], gpus=use, ctx=ctx, tries=1)
            self._step(rec, f"loading on GPU {','.join(map(str, use))} as {r['role']} with a {ctx:,}-token context "
                            "(a model new to the box downloads and compiles first: 5 to 15 minutes on a T4)", "loading")
        await self._finish_llm(rec, tries=1)

    async def _finish_llm(self, rec: dict, tries: int) -> None:
        ok, why = await self._wait_ready(rec)
        if not ok:
            tail = self._log_tail(rec.get("role") or "")
            await self._unload(rec, None)
            if tries < 2 and "cancel" not in why and int(rec.get("ctx") or 0) > 4096:
                await asyncio.sleep(45)  # the old server's memory comes back
                async with self.lock:
                    ctx = max(4096, int(rec["ctx"]) // 2)
                    try:
                        r = self.hub.nirmana.load({"hf": rec["hf"], "gpus": rec.get("gpus") or [], "ctx": ctx, "extra": True})
                    except ApiError as e:
                        self._fail(rec, f"{why}; the second try could not be placed: {e.message}")
                        return
                    rec.update(role=r["role"], ctx=ctx, tries=tries + 1)
                    self._step(rec, f"the first start failed ({why}); trying once more with a {ctx:,}-token context", "loading")
                await self._finish_llm(rec, tries + 1)
                return
            self._fail(rec, f"{why} (after {tries} {'try' if tries == 1 else 'tries'})" + (f". Server log: {tail}" if tail else ""))
            return
        await self._test_llm(rec)

    async def _wait_ready(self, rec: dict) -> tuple[bool, str]:
        nm, role = self.hub.nirmana, rec["role"]
        deadline, last, first_bad, n_bad, bad = time.time() + LLM_WAIT_S, "", 0.0, 0, ""
        while time.time() < deadline:
            if rec.get("cancel"):
                return False, "cancelled"
            if self.hub.cfg.demo:
                return True, ""
            st = {s.get("id"): s for s in read_boot(self.hub.cfg.data_dir).get("steps") or []}.get("model:" + role) or {}
            status, detail = st.get("status") or "", str(st.get("detail") or "")
            if status == "failed":
                return False, detail or "the server failed to start"
            if status in ("ready", "done") and nm._hub_model(role):
                return True, ""
            if detail and detail != last:
                last = detail
                self._step(rec, detail)
                if FATAL.search(detail):  # each supervisor restart logs it again, between other lines
                    n_bad, bad = n_bad + 1, detail
                    first_bad = first_bad or time.time()
            if first_bad and (n_bad >= 3 or time.time() - first_bad > FATAL_S):
                return False, f"the server keeps failing to start ({n_bad}x): {bad[:300]}"
            await asyncio.sleep(5)
        return False, f"the server did not answer within {LLM_WAIT_S // 60} minutes"

    def _log_tail(self, role: str) -> str:
        if not role:
            return ""
        p = Path(self.hub.cfg.data_dir) / "logs" / f"{role}.vllm.log"
        try:
            with open(p, "rb") as f:
                f.seek(0, 2)
                f.seek(max(f.tell() - 6000, 0))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return ""
        errs = [ln.strip() for ln in lines if re.search(r"error|exception|out of memory|not supported", ln, re.I)]
        return (errs[-1] if errs else (lines[-1].strip() if lines else ""))[:400]

    async def _test_llm(self, rec: dict) -> None:
        self._step(rec, "the server is up: probing it", "testing")
        ok, test = await self._probe(rec)
        rec["test"] = test
        if ok:
            rec["last_used"] = now()
            self._step(rec, f"ready as {rec['role']}: " + "; ".join(f"{'passed' if p['ok'] else 'FAILED'} \"{p['prompt'][:50]}\""
                                                                    for p in test.get("probes") or []) or "ready", "ready")
            return
        bad = next((p for p in test.get("probes") or [] if not p["ok"]), {})
        await self._unload(rec, None)
        self._fail(rec, f"the probe failed: asked \"{bad.get('prompt', '')[:80]}\", expected \"{bad.get('expect', '')}\", "
                        f"got \"{(bad.get('answer') or bad.get('error') or '')[:160]}\". It was removed again.")

    async def _probe(self, rec: dict) -> tuple[bool, dict]:
        nm = self.hub.nirmana
        hm = nm._hub_model(rec["role"]) if rec.get("role") else None
        if self.hub.cfg.demo or not hm:
            if self.hub.cfg.demo:
                return True, {"probes": [], "note": "demo: nothing is served, so nothing was probed"}
            return False, {"probes": [{"prompt": "(find the model)", "expect": "", "ok": False, "answer": "", "error": "the hub has no model for this role"}]}
        model = {**hm, "extra_body": {**(hm.get("extra_body") or {}), **NO_THINK}}
        results = []
        for pr in [PROBE] + ([rec["probe"]] if rec.get("probe") else []):
            t0 = time.time()
            try:
                text, _, usage = await stream_chat(self.hub.http, model, [{"role": "user", "content": pr["prompt"]}], max_tokens=400, timeout_s=300)
            except ChatError as e:
                results.append({"prompt": pr["prompt"][:300], "expect": pr.get("expect", ""), "ok": False, "answer": "", "error": str(e)[:300]})
                continue
            text = strip_think(text or "").strip()
            dt = time.time() - t0
            toks = (usage or {}).get("completion_tokens")
            results.append({"prompt": pr["prompt"][:300], "expect": pr.get("expect", ""), "answer": text[:600],
                            "ok": bool(text) and (not pr.get("expect") or pr["expect"].lower() in text.lower()),
                            "seconds": round(dt, 2), "tok_s": round(toks / dt, 1) if toks and dt > 0 else None})
        return all(r["ok"] for r in results), {"probes": results}

    async def _unload(self, rec: dict, why: str | None) -> None:
        role = rec.get("role")
        if role and role not in ("deep", "reader") and any(s.get("role") == role for s in self.hub.nirmana._layout().get("servers") or []):
            try:
                await self.hub.nirmana.remove(role)
            except ApiError:
                pass
        if why:
            self._step(rec, why, "removed")

    # ------------------------------------------------------------ tool

    async def _tool(self, rec: dict) -> None:
        info = await asyncio.to_thread(self._info, rec["hf"])
        if not info:
            raise ApiError(404, f"{rec['hf']} is not on Hugging Face (or it is private)")
        task = rec.get("task") or info.get("pipeline_tag") or ""
        rec["task"] = task
        if task not in TOOL_TASKS:
            raise ApiError(400, f"{rec['hf']} is a {task or 'model with no task tag'}; a tool model does one of: {', '.join(sorted(TOOL_TASKS))}. "
                                "For a chat model, add it with --kind llm.")
        if info.get("gated") and not (os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")):
            raise ApiError(403, f"{rec['hf']} is gated: it needs a Hugging Face token with access, which this box does not have")
        size = catalog._bytes(info.get("safetensors") or {}) / catalog.GIB
        if size <= 0:  # no safetensors summary: the repo's storage (every format in it) is an upper bound
            size = float(info.get("usedStorage") or 0) / catalog.GIB / 2
        rec["weights_gib"] = round(size, 2)
        if size > TOOL_MAX_GIB:
            raise ApiError(400, f"{rec['hf']} is about {size:.1f} GB: tool models stay under {TOOL_MAX_GIB:.0f} GB (add it with --kind llm if it chats)")
        self._step(rec, f"{task}, about {size:.2f} GB: downloading it and running it once on a sample", "testing")
        env = {**os.environ, "TOKENIZERS_PARALLELISM": "false", "TRANSFORMERS_VERBOSITY": "error"}
        cmd = [sys.executable, "-m", "sabha.modeltools", "selftest", rec["hf"], "--task", task]
        try:
            p = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=TOOL_TEST_S, cwd=str(APP), env=env)
        except subprocess.TimeoutExpired:
            raise ApiError(504, f"the test did not finish within {TOOL_TEST_S // 60} minutes") from None
        out = None
        for ln in reversed((p.stdout or "").strip().splitlines()):
            if ln.startswith("{"):
                try:
                    out = json.loads(ln)
                    break
                except ValueError:
                    pass
        if p.returncode != 0 or not out or not out.get("ok"):
            err = (out or {}).get("error") or _last_error(p.stderr) or f"exit code {p.returncode}"
            rec["test"] = out
            raise ApiError(500, f"the test run failed: {err}")
        rec["test"] = out
        self._step(rec, f"ready: on the sample it gave {json.dumps(out.get('output'), ensure_ascii=False)[:220]} "
                        f"({out.get('load_s')} s to load on {out.get('device')}, {out.get('run_s')} s to run)", "ready")

    async def retest(self, pid: str) -> dict:
        rec = self.get(pid)
        if rec.get("status") != "ready":
            raise ApiError(409, f"only a ready model can be tested again (this one is {rec.get('status')})")
        if rec["kind"] == "llm":
            ok, test = await self._probe(rec)
            rec["test"] = test
            self._step(rec, "tested again: " + ("passed" if ok else "FAILED"))
        else:
            self._spawn(self._tool(rec))
        return rec

    async def remove(self, pid: str) -> dict:
        rec = self.get(pid)
        rec["cancel"] = True
        if rec.get("kind") == "llm":
            await self._unload(rec, "removed")
        else:
            d = hf_cache_dir(rec["hf"])
            if d.is_dir():
                await asyncio.to_thread(shutil.rmtree, d, True)
            self._step(rec, "removed (its download was deleted)", "removed")
        return rec

    # ------------------------------------------------------------ find + ask

    def find(self, q: str, kind: str, task: str) -> dict:
        q = " ".join(str(q or "").split())[:80]
        if kind == "llm":
            nm, out = self.hub.nirmana, []
            gpus = nm._gpus()
            for m in catalog.search(q, 10) if len(q) >= 2 else []:
                fit, why = "no", ""
                for use in [[g["index"]] for g in gpus] + ([[g["index"] for g in gpus]] if len(gpus) > 1 else []):
                    try:
                        p = nm.plan({"hf": m["hf"], "gpus": use})
                    except ApiError as e:
                        why = e.message
                        continue
                    if p["fits"] != "no":
                        fit, why = p["fits"], f"GPU {','.join(map(str, use))}: {p['why']}"
                        break
                    why = p["why"]
                out.append({"hf": m["hf"], "label": m.get("label"), "weights_gib": m.get("weights_gib"), "fits": fit, "why": why,
                            "note": m.get("note") or ""})
            return {"kind": "llm", "models": out}
        params = {"search": q, "sort": "downloads", "direction": "-1", "limit": "20"}
        if task:
            params["pipeline_tag"] = task
        url = catalog.HF_API + "models?" + urllib.parse.urlencode(params) + "&expand[]=pipeline_tag&expand[]=downloads&expand[]=safetensors&expand[]=gated"
        out = []
        for r in catalog._get(url, ttl=600) or []:
            tag = r.get("pipeline_tag") or ""
            if tag not in TOOL_TASKS or r.get("gated"):
                continue
            size = catalog._bytes(r.get("safetensors") or {}) / catalog.GIB
            if size > TOOL_MAX_GIB:
                continue
            out.append({"hf": r.get("id"), "task": tag, "downloads": int(r.get("downloads") or 0), "weights_gib": round(size, 2) if size else None})
        return {"kind": "tool", "models": out[:10]}

    async def ask(self, body: dict) -> dict:
        ref = str(body.get("model") or "").strip()
        rec = self.recs.get(ref) or next((r for r in self.recs.values() if r.get("role") == ref and r.get("status") == "ready"), None)
        role = rec["role"] if rec and rec.get("role") else ref
        model = self.hub.nirmana._model_for(role) if role else None
        if model is None:
            raise ApiError(404, f"no language model called {ref!r} on this box (see `models`)")
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise ApiError(400, "prompt must be a non-empty string")
        if not body.get("think"):
            model = {**model, "extra_body": {**(model.get("extra_body") or {}), **NO_THINK}}
        msgs = ([{"role": "system", "content": str(body["system"])[:4000]}] if body.get("system") else []) + [{"role": "user", "content": prompt[:60000]}]
        t0 = time.time()
        try:
            text, _, usage = await stream_chat(self.hub.http, model, msgs, max_tokens=max(16, min(int(body.get("max_tokens") or 800), 4000)), timeout_s=600)
        except ChatError as e:
            raise ApiError(502, f"the model did not answer: {e}") from None
        if rec:
            rec["last_used"] = now()
            self._save()
        return {"model": model.get("name"), "text": strip_think(text or "").strip(), "seconds": round(time.time() - t0, 2),
                "usage": usage or {}}


def _last_error(stderr: str) -> str:
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    errs = [ln for ln in lines if re.match(r"\w*(Error|Exception)\b", ln)]
    return ((errs or lines or [""])[-1])[:400]


def add_routes(router, hub_of, body_of) -> None:
    def pv(request) -> Provisioner:
        return hub_of(request).provision

    async def listing(request):
        return web.json_response(pv(request).listing())

    async def find(request):
        q = request.query
        return web.json_response(await asyncio.to_thread(pv(request).find, q.get("q", ""), q.get("kind", "tool"), q.get("task", "")))

    async def create(request):
        return web.json_response(pv(request).request(await body_of(request)), status=201)

    async def one(request):
        return web.json_response(pv(request).get(request.match_info["id"]))

    async def test(request):
        return web.json_response(await pv(request).retest(request.match_info["id"]))

    async def remove(request):
        return web.json_response(await pv(request).remove(request.match_info["id"]))

    async def ask(request):
        return web.json_response(await pv(request).ask(await body_of(request)))

    router.add_get("/api/provision", listing)
    router.add_get("/api/provision/find", find)
    router.add_post("/api/provision", create)
    router.add_post("/api/provision/ask", ask)
    router.add_get("/api/provision/{id}", one)
    router.add_post("/api/provision/{id}/test", test)
    router.add_delete("/api/provision/{id}", remove)
