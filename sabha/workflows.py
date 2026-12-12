"""MakeYourWorkFlow: visual multi-agent play & workflow engine for Nirmana.

Users wire agents visually on a stage, assign any loaded model on the box to each agent,
choose the communication style on every wire (full reply, summary brief, critique, JSON,
prompt+reply, or a multi-round feedback loop), and press Play to watch messages travel
between agents live with streaming speech bubbles and interactive human feedback loops.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

from . import webtools
from .talk import ChatError, stream_chat, strip_think
from .util import ApiError, mock_speed, new_id, now, short

log = logging.getLogger("sabha.workflows")

MAX_NODES = 10
MAX_EDGES = 20
MAX_RUNS = 120

COMM_TYPES = [
    {"id": "full", "label": "Full Reply", "badge": "Full", "color": "#8B7CF6",
     "desc": "Passes the full message from the sender directly to the next agent."},
    {"id": "prompt_plus", "label": "Goal + Reply", "badge": "Goal+Reply", "color": "#52A9FF",
     "desc": "Sends both the original user task and the sender's reply together."},
    {"id": "summary", "label": "Distilled Brief", "badge": "Brief", "color": "#3DD68C",
     "desc": "Frames the handoff as key takeaways & structured points to build on."},
    {"id": "critique", "label": "Critique & Gaps", "badge": "Critique", "color": "#FFB224",
     "desc": "Asks the receiver to audit flaws, edge cases, and concrete improvements."},
    {"id": "json", "label": "Structured JSON", "badge": "JSON", "color": "#E58AD0",
     "desc": "Instructs strict structured key-value / JSON handoff between agents."},
    {"id": "feedback", "label": "Feedback Loop", "badge": "Loop", "color": "#FF6BB5",
     "desc": "Sends revision feedback back upstream until approved or max rounds reached."},
]
COMM_IDS = {c["id"] for c in COMM_TYPES}
HUES = ("lilac", "sky", "mint", "sun", "rose", "coral")
NODE_KINDS = ("agent", "search", "judge")
APPROVE_HEAD_RE = re.compile(r"^\W*(APPROVED|LGTM|READY\s+TO\s+SHIP|NO\s+CHANGES\s+NEEDED)\b", re.I)
REJECT_RE = re.compile(r"\b(NOT\s+APPROVED|REJECTED|CRITICAL\s+.*FAILURES)\b", re.I)


def _is_approved(text: str) -> bool:
    s = (text or "").strip()
    if not s or REJECT_RE.search(s[:220]):
        return False
    return bool(APPROVE_HEAD_RE.match(s[:140]))

WF_TEMPLATES = [
    {
        "id": "writer-critic-play",
        "name": "Writer ↔ Critic Loop",
        "blurb": "Agent 1 drafts on GPU 0, Agent 2 critiques on GPU 1, and a live feedback wire loops back for revision until approved.",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Agent 1", "role": "Drafter", "hue": "lilac", "model": "deep",
             "system": "You are Agent 1 (Drafter). Write a clear, sharp, complete response to the user's request. If you receive feedback from Agent 2, keep what works and fix every cited issue cleanly.",
             "max_tokens": 1400, "x": 70, "y": 115},
            {"id": "n2", "kind": "judge", "name": "Agent 2", "role": "Critic", "hue": "sky", "model": "reader",
             "system": "You are Agent 2 (Critic). Review Agent 1's draft carefully for gaps, logic bugs, or fluff. If it is genuinely solid, start with APPROVED and give a crisp 2-line verdict. Otherwise list 2-3 exact fixes for Agent 1.",
             "max_tokens": 650, "x": 460, "y": 115},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "prompt_plus", "note": "Review draft against the original goal", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n1", "comm": "feedback", "note": "Revise with critic fixes unless APPROVED", "max_rounds": 2},
        ],
    },
    {
        "id": "parallel-council-judge",
        "name": "Parallel Council → Judge",
        "blurb": "Two agents on separate GPUs tackle the task simultaneously from opposing angles, then a Judge synthesizes the winning answer.",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Agent 1", "role": "Builder", "hue": "lilac", "model": "deep",
             "system": "You are Agent 1 (Builder). Propose the cleanest, most practical concrete solution with clear steps or code.",
             "max_tokens": 750, "x": 60, "y": 40},
            {"id": "n2", "kind": "agent", "name": "Agent 2", "role": "Challenger", "hue": "sky", "model": "reader",
             "system": "You are Agent 2 (Challenger). Propose an alternative angle, uncover hidden edge cases, trade-offs, and failure modes.",
             "max_tokens": 750, "x": 60, "y": 245},
            {"id": "n3", "kind": "judge", "name": "Agent 3", "role": "Judge", "hue": "mint", "model": "deep",
             "system": "You are Agent 3 (Judge). Compare both agents' perspectives, pick the strongest parts of each, resolve contradictions, and write one definitive final answer.",
             "max_tokens": 900, "x": 480, "y": 140},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n3", "comm": "full", "note": "Builder's concrete proposal", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n3", "comm": "critique", "note": "Challenger's trade-offs & edge cases", "max_rounds": 1},
        ],
    },
    {
        "id": "scout-analyst-builder",
        "name": "Scout → Analyst → Builder",
        "blurb": "Live web search feeds an Analyst on GPU 1, who hands off structured facts to a Builder on GPU 0.",
        "nodes": [
            {"id": "n1", "kind": "search", "name": "Web Scout", "role": "Search", "hue": "mint", "model": "",
             "system": "Search the web for fresh facts and sources.", "max_tokens": 400, "x": 40, "y": 120},
            {"id": "n2", "kind": "agent", "name": "Agent 1", "role": "Analyst", "hue": "sky", "model": "reader",
             "system": "You are Agent 1 (Analyst). Distill the search results into verified facts, numbers, and key takeaways with source URLs.",
             "max_tokens": 700, "x": 340, "y": 120},
            {"id": "n3", "kind": "agent", "name": "Agent 2", "role": "Builder", "hue": "lilac", "model": "deep",
             "system": "You are Agent 2 (Builder). Turn the analyst's verified brief into an actionable, clear final answer for the user.",
             "max_tokens": 900, "x": 650, "y": 120},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "summary", "note": "Raw search hits to distill", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n3", "comm": "json", "note": "Pass verified facts & citations cleanly", "max_rounds": 1},
        ],
    },
]


class WorkflowEngine:
    def __init__(self, nirmana):
        self.nm = nirmana
        self.hub = nirmana.hub
        self.wf_dir = nirmana.home / "workflows"
        self.run_dir = nirmana.home / "wf_runs"
        self.wf_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.runs: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self._load_runs()

    def _read(self, p: Path, default=None):
        try:
            return json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            return default

    def _write(self, p: Path, obj) -> None:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def _load_runs(self) -> None:
        for p in sorted(self.run_dir.glob("*.json")):
            r = self._read(p)
            if isinstance(r, dict) and r.get("id"):
                if r.get("status") == "running":
                    r["status"] = "stopped"
                    r["error"] = "hub restarted during run"
                self.runs[r["id"]] = r

    async def close(self) -> None:
        for t in list(self.tasks.values()):
            t.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    # ------------------------------------------------------------ CRUD

    def _clean(self, body: dict, wid: str | None = None) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "workflow must be a JSON object")
        name = short(str(body.get("name") or "Untitled Play"), 60)
        nodes_in = body.get("nodes")
        if not isinstance(nodes_in, list) or not nodes_in:
            raise ApiError(400, "add at least one agent node to the workflow")
        if len(nodes_in) > MAX_NODES:
            raise ApiError(400, f"at most {MAX_NODES} nodes per workflow")
        nodes = []
        seen = set()
        for i, n in enumerate(nodes_in):
            if not isinstance(n, dict):
                raise ApiError(400, "each node must be an object")
            nid = str(n.get("id") or f"n{i + 1}")[:24]
            if nid in seen:
                nid = new_id("nd")
            seen.add(nid)
            kind = str(n.get("kind") or "agent")
            if kind not in NODE_KINDS:
                kind = "agent"
            hue = str(n.get("hue") or HUES[i % len(HUES)])
            if hue not in HUES:
                hue = HUES[i % len(HUES)]
            nodes.append({
                "id": nid,
                "kind": kind,
                "name": short(str(n.get("name") or f"Agent {i + 1}"), 40),
                "role": short(str(n.get("role") or ("Search" if kind == "search" else ("Judge" if kind == "judge" else "Agent"))), 32),
                "hue": hue,
                "model": str(n.get("model") or ("" if kind == "search" else ("deep" if i % 2 == 0 else "reader")))[:80],
                "system": str(n.get("system") or "")[:4000],
                "max_tokens": max(64, min(int(n.get("max_tokens") or 1200), 4096)),
                "x": int(float(n.get("x") if n.get("x") is not None else 60 + i * 330)),
                "y": int(float(n.get("y") if n.get("y") is not None else 110)),
            })
        edges_in = body.get("edges") or []
        if not isinstance(edges_in, list):
            raise ApiError(400, "edges must be a list")
        edges = []
        for i, e in enumerate(edges_in[:MAX_EDGES]):
            if not isinstance(e, dict):
                continue
            src, dst = str(e.get("from") or ""), str(e.get("to") or "")
            if src not in seen or dst not in seen or src == dst:
                continue
            comm = str(e.get("comm") or "full")
            if comm not in COMM_IDS:
                comm = "full"
            edges.append({
                "id": str(e.get("id") or f"e{i + 1}")[:24],
                "from": src,
                "to": dst,
                "comm": comm,
                "note": short(str(e.get("note") or ""), 160),
                "max_rounds": max(1, min(int(e.get("max_rounds") or (2 if comm == "feedback" else 1)), 5)),
            })
        old = self._read(self.wf_dir / f"{wid}.json") if wid else None
        return {
            "id": wid or new_id("wf"),
            "name": name,
            "blurb": short(str(body.get("blurb") or ""), 200),
            "nodes": nodes,
            "edges": edges,
            "created_ts": (old or {}).get("created_ts") or now(),
            "updated_ts": now(),
        }

    def listing(self) -> dict:
        wfs = []
        for p in self.wf_dir.glob("*.json"):
            w = self._read(p)
            if isinstance(w, dict) and w.get("id"):
                wfs.append(w)
        wfs.sort(key=lambda w: -(w.get("updated_ts") or 0))
        runs = sorted(self.runs.values(), key=lambda r: -(r.get("created_ts") or 0))[:30]
        favs = self.nm.favorites.listing()["plays"] if getattr(self.nm, "favorites", None) else []
        return {"workflows": wfs, "favorites": favs, "templates": WF_TEMPLATES, "comms": COMM_TYPES,
                "runs": [self._brief(r) for r in runs]}

    def save(self, body: dict, wid: str | None = None) -> dict:
        if wid and not (self.wf_dir / f"{wid}.json").exists():
            raise ApiError(404, "workflow not found")
        wf = self._clean(body, wid)
        self._write(self.wf_dir / f"{wf['id']}.json", wf)
        return wf

    def delete(self, wid: str) -> None:
        p = self.wf_dir / f"{wid}.json"
        if not p.exists():
            raise ApiError(404, "workflow not found")
        p.unlink()

    def _brief(self, r: dict) -> dict:
        return {
            "id": r.get("id"), "workflow_id": r.get("workflow_id"), "workflow_name": r.get("workflow_name"),
            "status": r.get("status"), "created_ts": r.get("created_ts"), "ended_ts": r.get("ended_ts"),
            "ms": r.get("ms"), "rounds": r.get("rounds", 1), "input": short(r.get("input") or "", 120),
            "output": short(r.get("output") or "", 200), "error": r.get("error") or "",
            "feedback": r.get("feedback") or [],
        }

    def get_run(self, rid: str) -> dict:
        r = self.runs.get(rid)
        if r is None:
            raise ApiError(404, "workflow run not found")
        return r

    def stop_run(self, rid: str) -> dict:
        r = self.get_run(rid)
        t = self.tasks.get(rid)
        if t and not t.done():
            t.cancel()
        return r

    # ------------------------------------------------------------ Run & Play

    def start_run(self, body: dict) -> dict:
        text = str(body.get("input") or "").strip()
        if not text:
            raise ApiError(400, "give the workflow a prompt or task to play")
        if body.get("workflow_id"):
            wf = self._read(self.wf_dir / f"{body['workflow_id']}.json")
            if not wf and getattr(self.nm, "favorites", None):
                wf = self.nm.favorites.find_play(body["workflow_id"])
            if not wf:
                wf = next((dict(t) for t in WF_TEMPLATES if t["id"] == body["workflow_id"]), None)
            if not wf:
                raise ApiError(404, "workflow not found")
        else:
            wf = self._clean(body.get("workflow") or {})
            wf["id"] = str((body.get("workflow") or {}).get("id") or "")
        if sum(1 for r in self.runs.values() if r.get("status") == "running") >= 4:
            raise ApiError(429, "four workflows are already playing: wait for one to finish")
        rid = new_id("wfr")
        human_fb = str(body.get("feedback_note") or "").strip()[:2000]
        prev_out = str(body.get("prev_output") or "").strip()[:8000]
        r = {
            "id": rid,
            "workflow_id": wf.get("id") or "",
            "workflow_name": wf["name"],
            "workflow": wf,
            "input": text[:20000],
            "human_feedback": human_fb,
            "prev_output": prev_out,
            "status": "running",
            "created_ts": now(),
            "ended_ts": None,
            "ms": 0,
            "rounds": 1,
            "output": "",
            "error": "",
            "active_nodes": [],
            "node_state": {
                n["id"]: {"id": n["id"], "name": n["name"], "role": n["role"], "kind": n["kind"], "hue": n["hue"],
                          "status": "waiting", "model": "", "output": "", "round": 0, "ms": 0, "ttft_ms": 0,
                          "tokens_out": 0, "error": ""}
                for n in wf["nodes"]
            },
            "transcript": [],  # chronological play log: [{round, step, node_id, name, role, model, comm_in, output, ms, tokens_out, approved?}]
            "feedback": [],
        }
        self.runs[rid] = r
        self._emit(r)
        self.tasks[rid] = asyncio.create_task(self._execute(r))
        self.tasks[rid].add_done_callback(lambda _t: self.tasks.pop(rid, None))
        self._trim()
        return r

    def add_feedback(self, rid: str, body: dict) -> dict:
        r = self.get_run(rid)
        rating = str(body.get("rating") or "").strip().lower()
        if rating not in ("", "up", "down"):
            raise ApiError(400, "rating must be up or down")
        note = str(body.get("note") or "").strip()[:2000]
        entry = {"ts": now(), "rating": rating, "note": note}
        r.setdefault("feedback", []).append(entry)
        self._emit(r)
        rerun_rec = None
        if body.get("rerun"):
            rerun_rec = self.start_run({
                "workflow": r["workflow"],
                "input": r["input"],
                "feedback_note": note or ("User liked the style — push it even sharper." if rating == "up" else "User wants a stronger, clearer revision."),
                "prev_output": r.get("output") or "",
            })
        return {"run": r, "feedback": entry, "rerun": rerun_rec}

    def _trim(self) -> None:
        old = sorted(self.runs.values(), key=lambda r: r.get("created_ts") or 0)[:-MAX_RUNS]
        for r in old:
            if r.get("status") != "running":
                self.runs.pop(r["id"], None)
                (self.run_dir / f"{r['id']}.json").unlink(missing_ok=True)

    def _emit(self, r: dict, save: bool = True) -> None:
        self.hub.bus.emit("nirmana.wf.run", {"run": r})
        if save:
            self._write(self.run_dir / f"{r['id']}.json", r)

    def _packet(self, r: dict, edge: dict, preview: str) -> None:
        self.hub.bus.emit("nirmana.wf.packet", {
            "run_id": r["id"], "edge_id": edge["id"], "from": edge["from"], "to": edge["to"],
            "comm": edge["comm"], "preview": short(preview, 140),
        }, ephemeral=True)

    def _delta(self, r: dict, nid: str, rnd: int, kind: str, s: str) -> None:
        self.hub.bus.emit("nirmana.wf.delta", {
            "run_id": r["id"], "node_id": nid, "round": rnd, kind: s,
        }, ephemeral=True)

    async def _execute(self, r: dict) -> None:
        wf = r["workflow"]
        nodes = {n["id"]: n for n in wf["nodes"]}
        edges = wf["edges"]
        fwd_edges = [e for e in edges if e["comm"] != "feedback"]
        fb_edges = [e for e in edges if e["comm"] == "feedback"]
        in_fwd = {nid: [e for e in fwd_edges if e["to"] == nid] for nid in nodes}
        out_fwd = {nid: [e for e in fwd_edges if e["from"] == nid] for nid in nodes}
        out_fb = {nid: [e for e in fb_edges if e["from"] == nid] for nid in nodes}

        t0 = time.time()
        outputs: dict[str, str] = {}
        edge_payloads: dict[str, list[tuple[dict, str, str]]] = {nid: [] for nid in nodes}
        fb_counts: dict[str, int] = {}
        step_no = 0

        def topo_waves(start_set: list[str]) -> list[list[str]]:
            """Group reachable nodes into parallel waves following forward edges."""
            reach = set()
            stack = list(start_set)
            while stack:
                u = stack.pop()
                if u in reach:
                    continue
                reach.add(u)
                for e in out_fwd.get(u, []):
                    stack.append(e["to"])
            indeg = {u: 0 for u in reach}
            for u in reach:
                for e in out_fwd.get(u, []):
                    if e["to"] in reach:
                        indeg[e["to"]] += 1
            waves = []
            ready = [u for u in wf["nodes"] if u["id"] in reach and indeg[u["id"]] == 0]
            ready_ids = [u["id"] for u in ready]
            visited = set()
            while ready_ids:
                waves.append(ready_ids)
                visited.update(ready_ids)
                nxt = []
                for u in ready_ids:
                    for e in out_fwd.get(u, []):
                        v = e["to"]
                        if v in reach:
                            indeg[v] -= 1
                            if indeg[v] == 0 and v not in visited and v not in nxt:
                                nxt.append(v)
                ready_ids = nxt
            rem = [n["id"] for n in wf["nodes"] if n["id"] in reach and n["id"] not in visited]
            if rem:
                waves.append(rem)
            return waves

        entry_ids = [n["id"] for n in wf["nodes"] if not in_fwd[n["id"]]] or [wf["nodes"][0]["id"]]
        cur_starts = entry_ids
        cur_round = 1
        max_total_rounds = 6

        try:
            while cur_starts and cur_round <= max_total_rounds:
                r["rounds"] = cur_round
                waves = topo_waves(cur_starts)
                next_loop_starts: list[str] = []

                for wave in waves:
                    r["active_nodes"] = list(wave)
                    for nid in wave:
                        ns = r["node_state"][nid]
                        ns.update(status="running", round=cur_round, output="", error="")
                    self._emit(r, save=False)

                    async def run_one(nid: str):
                        nonlocal step_no
                        node = nodes[nid]
                        ns = r["node_state"][nid]
                        ts = time.time()
                        incoming = list(edge_payloads.get(nid) or [])
                        prev_own = outputs.get(nid, "") if cur_round > 1 else ""
                        out = await self._run_node(r, node, ns, cur_round, incoming, prev_own)
                        ns["ms"] = int((time.time() - ts) * 1000)
                        ns["status"] = "done"
                        ns["output"] = out
                        outputs[nid] = out
                        step_no += 1
                        approved = _is_approved(out) if (node["kind"] == "judge" or out_fb.get(nid)) else None
                        r["transcript"].append({
                            "round": cur_round,
                            "step": step_no,
                            "node_id": nid,
                            "name": node["name"],
                            "role": node["role"],
                            "hue": node["hue"],
                            "model": ns["model"],
                            "comm_in": [e["comm"] for e, _, _ in incoming],
                            "output": out,
                            "ms": ns["ms"],
                            "tokens_out": ns["tokens_out"],
                            "approved": approved,
                        })
                        r["output"] = out
                        # Deliver forward wires with live packet animation
                        for e in out_fwd.get(nid, []):
                            edge_payloads.setdefault(e["to"], []).append((e, node["name"], out))
                            self._packet(r, e, out)
                        return nid, out

                    results = await asyncio.gather(*(run_one(nid) for nid in wave))
                    r["active_nodes"] = []
                    self._emit(r, save=False)

                    # Check feedback loop wires leaving any node that just ran
                    for nid, out in results:
                        for fe in out_fb.get(nid, []):
                            cnt = fb_counts.get(fe["id"], 0)
                            if _is_approved(out):
                                continue
                            if cnt < int(fe.get("max_rounds") or 2):
                                fb_counts[fe["id"]] = cnt + 1
                                target = fe["to"]
                                edge_payloads[target] = [(fe, nodes[nid]["name"], out)]
                                self._packet(r, fe, out)
                                if target not in next_loop_starts:
                                    next_loop_starts.append(target)

                if next_loop_starts:
                    cur_round += 1
                    cur_starts = next_loop_starts
                    # Clear stale forward payloads on nodes downstream of loop restart
                    for nid in nodes:
                        if nid not in next_loop_starts:
                            edge_payloads[nid] = []
                    await asyncio.sleep(0.25 / mock_speed())
                else:
                    break

            r["status"] = "done"
        except asyncio.CancelledError:
            r["status"], r["error"] = "stopped", "stopped by you"
            for ns in r["node_state"].values():
                if ns["status"] == "running":
                    ns["status"] = "stopped"
        except Exception as e:
            log.exception("workflow run failed")
            r["status"], r["error"] = "failed", str(e)

        r["active_nodes"] = []
        r["ended_ts"] = now()
        r["ms"] = int((time.time() - t0) * 1000)
        self._emit(r)

    def _build_prompt(self, r: dict, node: dict, rnd: int, incoming: list[tuple[dict, str, str]], prev_own: str = "") -> str:
        parts = []
        has_goal = False
        if not incoming:
            parts.append(f"USER TASK:\n{r['input']}")
            has_goal = True
        else:
            for e, sender, text in incoming:
                comm = e["comm"]
                note = f"\nHandoff instruction: {e['note']}" if e.get("note") else ""
                if comm == "prompt_plus":
                    if not has_goal:
                        parts.append(f"ORIGINAL USER TASK:\n{r['input']}")
                        has_goal = True
                    parts.append(f"MESSAGE FROM {sender} (Full Reply):{note}\n{text}")
                elif comm == "summary":
                    parts.append(f"DISTILLED BRIEF FROM {sender}:{note}\nExtract & build on the key points below:\n{text}")
                elif comm == "critique":
                    parts.append(f"CRITIQUE & GAPS FROM {sender}:{note}\nAudit, challenge, or address these points:\n{text}")
                elif comm == "json":
                    parts.append(f"STRUCTURED HANDOFF FROM {sender} (keep facts structured & precise):{note}\n{text}")
                elif comm == "feedback":
                    if not has_goal:
                        parts.append(f"ORIGINAL USER TASK:\n{r['input']}")
                        has_goal = True
                    if prev_own:
                        parts.append(f"YOUR PREVIOUS DRAFT (Round {rnd - 1}):\n{prev_own}")
                    parts.append(f"FEEDBACK LOOP (Round {rnd}) FROM {sender}:{note}\nKeep what already works in your previous draft and fix every issue raised below completely:\n{text}")
                else:
                    parts.append(f"MESSAGE FROM {sender}:{note}\n{text}")
            if not has_goal:
                parts.insert(0, f"ORIGINAL USER TASK (for context):\n{r['input']}")
        if r.get("human_feedback") and rnd == 1 and not incoming:
            if r.get("prev_output"):
                parts.append(f"PREVIOUS RESULT:\n{r['prev_output']}")
            parts.append(f"LIVE HUMAN FEEDBACK TO APPLY:\n{r['human_feedback']}")
        return "\n\n---\n\n".join(parts)

    async def _run_node(self, r: dict, node: dict, ns: dict, rnd: int, incoming: list[tuple[dict, str, str]], prev_own: str = "") -> str:
        prompt = self._build_prompt(r, node, rnd, incoming, prev_own=prev_own)
        if node["kind"] == "search":
            q = short(r["input"], 180)
            ns["model"] = "arXiv + web scout"
            sections = []
            try:
                kws = webtools.keywords(q, 4)
                papers = await asyncio.to_thread(webtools.papers, " ".join(kws[:3]) or q, 5)
                if not papers and len(kws) >= 2:
                    papers = await asyncio.to_thread(webtools.papers, " ".join(kws[:2]), 5)
                if papers:
                    plines = [
                        f"{k + 1}. **{p.get('title')}** ({p.get('id') or p.get('url')}, {p.get('published') or ''})\n   {short(p.get('summary') or p.get('abstract') or '', 320)}"
                        for k, p in enumerate(papers)
                    ]
                    sections.append("### arXiv Papers\n" + "\n".join(plines))
            except Exception:
                pass
            try:
                hits, engine = await asyncio.to_thread(webtools.search, q, 5)
                if hits:
                    wlines = [
                        f"{k + 1}. **{h.get('title') or h.get('url')}** {h.get('url', '')}"
                        + (f"\n   {short(h.get('snippet') or '', 260)}" if h.get("snippet") else "")
                        for k, h in enumerate(hits)
                    ]
                    sections.append(f"### Web Results ({engine or 'web'})\n" + "\n".join(wlines))
            except Exception:
                pass
            out = (f"Scout results for: {q}\n\n" + "\n\n".join(sections)) if sections else f"No search results for: {q}"
            self._delta(r, node["id"], rnd, "text", out)
            ns["tokens_out"] = max(1, len(out) // 4)
            return out

        model = self.nm._model_for(node.get("model") or "")
        if model is None:
            model = self.nm._model_for("deep") or self.nm._model_for("reader") or self.nm._model_for("")
        if model is None:
            raise ApiError(409, f"{node['name']}: no model is loaded on the box yet")
        model = self.hub.router.should_route_model(model) or model
        ns["model"] = model.get("name") or node.get("model") or ""
        sys_txt = node.get("system") or f"You are {node['name']} ({node['role']}). Reply clearly and concisely."
        msgs = [{"role": "system", "content": sys_txt}, {"role": "user", "content": prompt}]

        t0, first = time.time(), None
        chunks: list[str] = []
        think_chunks: list[str] = []

        def piece(kind: str, s: str) -> None:
            nonlocal first
            if kind == "text":
                first = first or time.time()
                chunks.append(s)
            elif kind == "thinking":
                think_chunks.append(s)
            self._delta(r, node["id"], rnd, kind, s)

        usage = None
        if model.get("kind") == "mock":
            await asyncio.sleep(0.35 / mock_speed())
            first = time.time()
            if node["kind"] == "judge" and rnd >= 2:
                demo_txt = f"APPROVED — Round {rnd} addresses all gaps cleanly and delivers a sharp answer for: {short(r['input'], 90)}"
            elif node["kind"] == "judge":
                demo_txt = f"Critique (Round {rnd}): Strong direction on '{short(r['input'], 70)}', but tighten the concrete example and add edge-case handling."
            else:
                demo_txt = f"**{node['name']} ({node['role']}, Round {rnd})**: Proposed solution for *{short(r['input'], 80)}* with clear structure and actionable steps."
            for w in re.findall(r"\S+\s*", demo_txt):
                piece("text", w)
                await asyncio.sleep(0.025 / mock_speed())
        else:
            no_think = {"chat_template_kwargs": {"enable_thinking": False}}
            for attempt in (1, 2):
                chunks.clear()
                think_chunks.clear()
                extra = {**(model.get("extra_body") or {}), **no_think}
                if attempt == 2:
                    extra["temperature"] = 0.35
                req_model = {**model, "extra_body": extra}
                try:
                    _, _, usage = await stream_chat(
                        self.hub.http, req_model, msgs, piece,
                        max_tokens=int(node.get("max_tokens") or 1200), timeout_s=600,
                    )
                except ChatError as e:
                    ns["error"] = str(e)
                    raise ApiError(502, f"{node['name']}: {e}") from None
                if strip_think("".join(chunks)).strip():
                    break

        ns["ttft_ms"] = int(((first or time.time()) - t0) * 1000)
        out = strip_think("".join(chunks)).strip() or "".join(think_chunks).strip()
        ns["tokens_out"] = (usage or {}).get("completion_tokens") or max(1, len(out) // 4)
        if not out:
            raise ApiError(502, f"{node['name']} returned an empty reply")
        return out
