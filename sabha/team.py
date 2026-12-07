"""Team: a lead agent runs a team of agents while the owner is away (PROTOCOL.md section 30).

The owner starts a team with a goal, a time budget and the seats it lends (POST /api/team {goal, hours, lend}). The
hub starts the lead as a Work mission with the `team` command (sabha/teamtools.py) on its PATH. The lead:

  team gpus                  each GPU: real free memory, the models on it, which seats are lent to the team
  team fit OWNER/NAME        would this model fit, GPU by GPU (size from Hugging Face, real free memory)
  team free ROLE             take a lent seat's model off its GPU; it comes back when the team returns
  models add OWNER/NAME      load a model into the free room (sabha/provision.py tests it before anyone uses it)
  team send AGENT "task" [--model ROLE]   a worker mission on any ready model
  team status / wait / result ID / stop ID

The lead sends the work and ends its turn. When every worker has finished, the hub wakes the lead with their
results (a mission note, so the lead resumes on the same session). When the lead finishes and every result has
reached it, the team RETURNS by itself: the models its agents added leave, the lent seats are put back exactly as
they were, and the owner gets an alert and a Talk card. A deadline backs this up: at the deadline the workers are
stopped and the lead gets one note to write its report; GRACE_S later the lead is stopped and the team returns.

State: <data>/team/teams.json. All team missions share one folder, <data>/team/<id>/.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import web

from .research_run import read_boot
from .util import ApiError, new_id, now, short

log = logging.getLogger("sabha.team")

FINISHED = ("done", "failed", "stopped")
GRACE_S = 20 * 60
MAX_MEMBERS = 24
MAX_RUNNING = 6
MAX_WAKES = 16
FREE_WAIT_S = 120
RESULT_CHARS = 12000
NOTE_CHARS = 2500

LEAD_BRIEF = """You lead a team of agents on this box. The owner is AWAY: nobody will answer questions, so decide yourself.

GOAL FROM THE OWNER:
{goal}

Deadline: {deadline} (box time). Agents you can send work to: {agents}.
Seats the owner lent you (you may take their model off the GPU to make room): {lend}.
Everyone on the team works in this same folder: {folder}

YOU ARE THE LEAD, NOT A WORKER. Do not write the deliverables (code, tests, documents) yourself: every piece of work
goes to an agent with `team send`. You plan, choose and load models, send tasks, check the results, and write
REPORT.md at the end. Running a worker's file to check it is fine; writing it for them is not.

Your commands (run them with your shell tool):
  team gpus                          each GPU: real free memory and the models (seats) on it
  team fit OWNER/NAME                would this language model fit, GPU by GPU
  team free ROLE                     take a lent seat's model off its GPU to make room (it comes back at the end)
  team load OWNER/NAME --why "..."   load a language model into free room; it waits until the model is tested and
                                     ready (a new model takes 5 to 15 minutes), then prints its SEAT NAME (m3, m4, ...)
  team send AGENT "task" --model SEAT    give an agent a task on that seat's model
  team status, team result N         the workers and their results
  models find WORDS --kind llm       search Hugging Face for language models

Steps:
1. `team gpus`.
2. Split the goal into 2 to 5 tasks. Each task must stand alone: what to produce and the file to write it to (inside
   the shared folder, for example builder-1/wordfreq.py).
3. If the goal asks for a particular kind of model: find candidates (`models find WORDS --kind llm`), check one with
   `team fit OWNER/NAME`. If no GPU has room and a seat is lent to you: `team free ROLE`. Then
   `team load OWNER/NAME` and note the SEAT NAME it prints. Only a seat name goes to --model, never OWNER/NAME.
4. `team send AGENT "task" --model SEAT` for each task. Without --model the agent uses its own model; check with
   `team gpus` that this model is still on the box.
5. Then END YOUR TURN with one line: WAITING FOR THE TEAM. Do not poll in a loop. The hub wakes you with every
   worker's result when they are all done.
6. When woken: check the results and the files. Send follow-up work if something is missing or wrong. When the goal
   is met (or the deadline is near), write REPORT.md in the shared folder: what was done, which models and why,
   the results, the files, what is still open. Then finish with a short summary.
When you finish, the models your team loaded leave and the lent seats come back by themselves."""

WORKER_BRIEF = """You are {agent}, working on a team led by {lead}. The owner is away: decide yourself, do not ask questions.

The team's goal: {goal}

YOUR TASK FROM THE LEAD:
{task}

Everyone works in this same folder: {folder}. Write your files where the task says (make the folder if needed),
so the lead can read them. Finish with a short summary: what you did, the files you wrote, what you could not do."""


class Team:
    def __init__(self, hub):
        self.hub = hub
        self.dir = Path(hub.cfg.data_dir) / "team"
        self.path = self.dir / "teams.json"
        self.teams: dict[str, dict] = {}
        self.lock = asyncio.Lock()
        self.watch: asyncio.Task | None = None
        self.tasks: set[asyncio.Task] = set()
        try:
            d = json.loads(self.path.read_text("utf-8"))
            self.teams = {t["id"]: t for t in d.get("teams") or [] if isinstance(t, dict) and t.get("id")}
        except (OSError, ValueError):
            pass

    # ------------------------------------------------------------ state

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"teams": list(self.teams.values())}, indent=1), "utf-8")
        tmp.replace(self.path)

    def _log(self, t: dict, text: str) -> None:
        t.setdefault("log", []).append({"ts": now(), "text": text})
        t["log"] = t["log"][-200:]
        t["updated"] = now()
        self._save()
        try:
            self.hub.bus.emit("team.updated", {"team": self.public(t)})
        except Exception:  # noqa: BLE001
            log.exception("team event")

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def start(self) -> None:
        self.watch = asyncio.get_running_loop().create_task(self._watch())

    async def close(self) -> None:
        for t in list(self.tasks) + ([self.watch] if self.watch else []):
            t.cancel()

    def _missions(self) -> dict:
        return self.hub.store.missions

    def _status(self, mid: str) -> str:
        m = self._missions().get(mid)
        return (m or {}).get("status") or "gone"

    def _active(self, mid: str) -> bool:
        return mid in self.hub.missions.active

    def public(self, t: dict) -> dict:
        out = {k: v for k, v in t.items() if k not in ("layout_before",)}
        ms = self._missions()
        out["lead_status"] = self._status(t["lead"]) if t.get("lead") else ""
        out["members"] = [{**m, "status": self._status(m["id"]), "result": ((ms.get(m["id"]) or {}).get("result_text") or "")[:600]}
                          for m in t.get("members") or []]
        out["report"] = t.get("report") or ((ms.get(t.get("lead") or "") or {}).get("result_text") or "")[:4000]
        return out

    def listing(self) -> dict:
        return {"teams": [self.public(t) for t in sorted(self.teams.values(), key=lambda x: -float(x.get("created") or 0))]}

    def get(self, tid: str) -> dict:
        t = self.teams.get(tid)
        if t is None:
            raise ApiError(404, "no such team")
        return t

    def team_of(self, mid: str) -> tuple[dict | None, bool]:
        """(team, is_lead) for a mission id."""
        for t in self.teams.values():
            if t.get("lead") == mid:
                return t, True
            if any(m["id"] == mid for m in t.get("members") or []):
                return t, False
        return None, False

    def _agent(self, ref: str) -> dict:
        ref = str(ref or "").strip()
        for a in self.hub.store.agents.values():
            if a["id"] == ref or (a.get("name") or "").lower() == ref.lower():
                return a
        names = ", ".join(sorted(a.get("name") or a["id"] for a in self.hub.store.agents.values()))
        raise ApiError(404, f"no agent called {ref!r}. Agents: {names}")

    def _layout_servers(self) -> list[dict]:
        return [dict(s) for s in self.hub.nirmana._layout().get("servers") or [] if isinstance(s, dict)]

    def _role_ready(self, role: str) -> tuple[bool, str]:
        nm = self.hub.nirmana
        hm = nm._hub_model(role)
        if self.hub.cfg.demo:
            return (hm is not None or role in {s.get("role") for s in self._layout_servers()}), ""
        if not any(s.get("role") == role for s in self._layout_servers()):
            if "/" in role:  # a Hugging Face id instead of a seat: the model is not loaded yet
                return False, (f"{role} is not loaded. Load it first: models add {role} --kind llm (it waits until the model "
                               "is tested and ready), then pass the seat name it prints (m3, m4, ...) to --model")
            return False, f"no {role} seat on the box (seats: {', '.join(str(s.get('role')) for s in self._layout_servers())}; see `team gpus`)"
        st = {s.get("id"): s for s in read_boot(self.hub.cfg.data_dir).get("steps") or []}.get("model:" + role) or {}
        if st.get("status") not in ("ready", "done") or hm is None:
            return False, f"{role} is not ready yet ({st.get('status') or 'unknown'}: {str(st.get('detail') or '')[:120]})"
        return True, ""

    # ------------------------------------------------------------ owner

    async def create(self, body: dict) -> dict:
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ApiError(400, "goal must say what the team should get done")
        try:
            hours = float(body.get("hours") or 2)
        except (TypeError, ValueError):
            raise ApiError(400, "hours must be a number") from None
        hours = min(max(hours, 0.05), 12.0)
        lead = self._agent(body.get("agent") or "Lead")
        servers = self._layout_servers()
        roles = [s.get("role") for s in servers]
        lend = [str(r) for r in body.get("lend") or [] if str(r)]
        bad = [r for r in lend if r not in roles]
        if bad:
            raise ApiError(400, f"no seat called {', '.join(bad)} on the box (seats: {', '.join(map(str, roles))})")
        lead_model = self.hub.store.models.get(lead.get("model_id") or "") or {}
        lead_role = next((r for r in roles if (lead_model.get("name") or "").endswith(f"({r})")), "")
        if lead_role and lead_role in lend:
            raise ApiError(400, f"the lead runs on {lead_role}: it cannot lend its own seat")
        tid = new_id("tm")
        deadline = now() + hours * 3600
        t = {"id": tid, "goal": goal[:4000], "title": (str(body.get("title") or "").strip() or goal.split("\n")[0])[:100],
             "status": "working", "created": now(), "updated": now(), "ended": None, "hours": hours, "deadline": deadline,
             "lend": lend, "freed": [], "layout_before": servers, "lead_agent": lead.get("name"), "lead": "",
             "members": [], "wakes": 0, "timeup": False, "log": [], "report": "", "returned": {}}
        self.teams[tid] = t
        (Path(self.hub.cfg.data_dir) / "team" / tid).mkdir(parents=True, exist_ok=True)
        agents = ", ".join(sorted(a.get("name") or a["id"] for a in self.hub.store.agents.values()))
        brief = LEAD_BRIEF.format(goal=goal, deadline=time.strftime("%H:%M", time.localtime(deadline)), agents=agents,
                                  lend=", ".join(lend) or "none", folder=str(Path(self.hub.cfg.data_dir) / "team" / tid))
        m = await self.hub.missions.create({"prompt": brief, "agent_id": lead["id"], "title": f"Team lead: {t['title']}"[:120],
                                            "thread_id": body.get("thread_id") or None,
                                            "_workspace": f"team/{tid}", "_env": {"SABHA_TEAM": tid}})
        t["lead"] = m["id"]
        self._log(t, f"started: {lead.get('name')} leads, {hours:g} h, lent seats: {', '.join(lend) or 'none'}")
        return self.public(t)

    async def stop(self, tid: str) -> dict:
        """The owner calls the team back now: stop everyone and return."""
        t = self.get(tid)
        if t["status"] != "working":
            return self.public(t)
        self._log(t, "the owner called the team back")
        for mid in [m["id"] for m in t["members"]] + [t["lead"]]:
            if self._active(mid):
                await self.hub.missions.stop(mid)
        await self._return(t, "called back by the owner")
        return self.public(t)

    # ------------------------------------------------------------ the lead's commands

    def _caller(self, body: dict, lead_only: bool) -> dict:
        mid = str(body.get("mission") or "")
        t, is_lead = self.team_of(mid)
        if t is None:
            raise ApiError(403, "this command works inside a team mission (the owner starts a team from the app)")
        if lead_only and not is_lead:
            raise ApiError(403, f"only the lead ({t.get('lead_agent')}) can do this; tell the lead in your summary instead")
        if t["status"] != "working":
            raise ApiError(409, f"the team has {t['status']}")
        return t

    def gpus(self, body: dict) -> dict:
        t, is_lead = self.team_of(str(body.get("mission") or ""))
        nm, servers = self.hub.nirmana, self._layout_servers()
        free = self.hub.provision._real_free_mb()
        steps = {s.get("id"): s for s in read_boot(self.hub.cfg.data_dir).get("steps") or []}
        added = {r.get("role"): r for r in self.hub.provision.recs.values() if r.get("role") and r.get("status") not in ("removed", "failed", "no_room")}
        out = []
        for g in nm._gpus():
            i = g["index"]
            seats = []
            for s in servers:
                if i not in (s.get("gpus") or []):
                    continue
                role = s.get("role")
                st = steps.get("model:" + role) or {}
                seats.append({"role": role, "label": s.get("label") or s.get("hf"), "hf": s.get("hf"), "util": s.get("util"),
                              "ctx": s.get("ctx"), "status": "ready" if self.hub.cfg.demo else (st.get("status") or "?"),
                              "lent": bool(t and role in t.get("lend", []) and role not in t.get("freed", [])),
                              "added_by_agent": role in added})
            out.append({"index": i, "name": g.get("name"), "total_gb": round(float(g.get("mem_mb") or 0) / 1024, 1),
                        "free_gb": round(free[i] / 1024, 1) if i in free else None,
                        "layout_share_free": round(max(0.92 - sum(float(s.get("util") or 0) for s in servers if i in (s.get("gpus") or [])), 0) / 0.9, 2),
                        "seats": seats})
        return {"gpus": out, "team": t["id"] if t else "", "lead": is_lead, "lend": (t or {}).get("lend", []),
                "freed": (t or {}).get("freed", [])}

    async def fit(self, body: dict) -> dict:
        hf = str(body.get("hf") or "").strip().strip("/")
        if hf.startswith("https://huggingface.co/"):
            hf = hf[len("https://huggingface.co/"):].strip("/")
        nm = self.hub.nirmana
        gpus = nm._gpus()
        free = self.hub.provision._real_free_mb()
        options = [[g["index"]] for g in gpus] + ([[g["index"] for g in gpus]] if len(gpus) > 1 else [])
        rows, model = [], {}
        for use in options:
            try:
                p = await asyncio.to_thread(nm.plan, {"hf": hf, "gpus": use, "ctx": int(body.get("ctx") or 16384)})
            except ApiError as e:
                raise ApiError(e.status, e.message) from None
            model = p.get("model") or model
            need = {g["index"]: float(p.get("util") or 0.9) * float(g["mem_mb"]) for g in gpus if g["index"] in use}
            short = [i for i in use if i in free and p["fits"] != "no" and free[i] < need[i] - 256]
            rows.append({"gpus": use, "fits": "no" if short else p["fits"], "ctx_fit": p.get("ctx_fit"),
                         "why": (f"the layout has room but GPU {short[0]} has only {free[short[0]] / 1024:.1f} GB really free"
                                 if short else p.get("why") or "")})
        return {"hf": hf, "label": model.get("label"), "weights_gb": model.get("weights_gib"), "options": rows}

    async def free(self, body: dict) -> dict:
        t = self._caller(body, lead_only=True)
        role = str(body.get("role") or "")
        if role not in t["lend"]:
            raise ApiError(403, f"{role or 'that seat'} is not lent to the team (lent: {', '.join(t['lend']) or 'none'})")
        if role in t["freed"]:
            return {"freed": role, "note": f"{role} is already off its GPU"}
        srv = next((s for s in self._layout_servers() if s.get("role") == role), None)
        if srv is None:
            raise ApiError(404, f"{role} is not on the box")
        busy = [m for m in t["members"] if self._active(m["id"]) and m.get("model") == role]
        if busy:
            raise ApiError(409, f"{role} is in use by {', '.join(m['agent'] for m in busy)}: wait until they finish")
        before = self.hub.provision._real_free_mb()
        res = await self.hub.nirmana.remove(role)
        t["freed"].append(role)
        self._log(t, f"the lead took {role} ({srv.get('label') or srv.get('hf')}) off GPU {','.join(map(str, srv.get('gpus') or []))}")
        waited = 0.0
        if before and not self.hub.cfg.demo:  # wait until the memory is really back, so `models add` sees the room
            t0 = time.time()
            while time.time() - t0 < FREE_WAIT_S:
                await asyncio.sleep(5)
                cur = self.hub.provision._real_free_mb()
                if all(cur.get(i, 0) > before.get(i, 0) + 2048 for i in srv.get("gpus") or []):
                    break
            waited = round(time.time() - t0)
        return {"freed": role, "note": res.get("note", ""), "waited_s": waited, "gpus": self.gpus(body)["gpus"]}

    async def send(self, body: dict) -> dict:
        t = self._caller(body, lead_only=True)
        task = str(body.get("task") or "").strip()
        if not task:
            raise ApiError(400, "say what the agent should do")
        if len(t["members"]) >= MAX_MEMBERS:
            raise ApiError(409, f"the team already sent {MAX_MEMBERS} tasks; finish with what you have")
        running = [m for m in t["members"] if self._status(m["id"]) not in FINISHED]
        if len(running) >= MAX_RUNNING:
            raise ApiError(409, f"{len(running)} workers are still busy; end your turn and wait for them")
        agent = self._agent(body.get("agent") or "")
        if agent.get("name") == t.get("lead_agent") and not body.get("model"):
            pass  # the lead's own agent may work as a worker too (on its own or another model)
        role = str(body.get("model") or "")
        model_id = None
        if role:
            ok, why = self._role_ready(role)
            if not ok:
                raise ApiError(409, why)
            hm = self.hub.nirmana._hub_model(role)
            model_id = hm["id"] if hm else None
        else:
            if not self.hub.store.models.get(agent.get("model_id") or ""):
                raise ApiError(409, f"{agent.get('name')} has no model on the box: pass --model ROLE (see `team gpus`)")
            mm = self.hub.store.models.get(agent.get("model_id") or "") or {}
            role = next((r for r in (s.get("role") for s in self._layout_servers()) if (mm.get("name") or "").endswith(f"({r})")), "")
            if role in t["freed"]:
                raise ApiError(409, f"{agent.get('name')}'s model ({role}) was taken off the box: pass --model ROLE")
        n = len(t["members"]) + 1
        title = (str(body.get("title") or "").strip() or task.split("\n")[0])[:90]
        brief = WORKER_BRIEF.format(agent=agent.get("name"), lead=t.get("lead_agent"), goal=t["goal"][:1500], task=task[:6000],
                                    folder=str(Path(self.hub.cfg.data_dir) / "team" / t["id"]))
        m = await self.hub.missions.create({"prompt": brief, "agent_id": agent["id"], "title": f"{agent.get('name')} #{n}: {title}"[:120],
                                            "_workspace": f"team/{t['id']}", "_env": {"SABHA_TEAM": t["id"]},
                                            "_model_id": model_id})
        rec = {"id": m["id"], "n": n, "agent": agent.get("name"), "model": role, "title": title, "task": task[:2000],
               "sent": now(), "delivered": False}
        t["members"].append(rec)
        self._log(t, f"sent {agent.get('name')} #{n}" + (f" on {role}" if role else "") + f": {title}")
        return {"sent": rec, "mission": m["id"]}

    def status(self, body: dict) -> dict:
        t, is_lead = self.team_of(str(body.get("mission") or ""))
        if t is None:
            raise ApiError(403, "this command works inside a team mission")
        ms = self._missions()
        rows = []
        for m in t["members"]:
            mm = ms.get(m["id"]) or {}
            rows.append({**m, "status": mm.get("status") or "gone", "error": mm.get("error") or "",
                         "secs": round((float(mm.get("ended_ts") or now()) - float(mm.get("started_ts") or m["sent"]))),
                         "result": (mm.get("result_text") or "")[:400]})
        return {"team": t["id"], "status": t["status"], "goal": t["goal"][:500], "lead": t.get("lead_agent"),
                "left_s": round(float(t["deadline"]) - now()), "members": rows, "folder": str(Path(self.hub.cfg.data_dir) / "team" / t["id"])}

    def result(self, body: dict) -> dict:
        t, is_lead = self.team_of(str(body.get("mission") or ""))
        if t is None:
            raise ApiError(403, "this command works inside a team mission")
        rid = str(body.get("id") or "")
        rec = next((m for m in t["members"] if m["id"] == rid or str(m["n"]) == rid.lstrip("#")), None)
        if rec is None:
            raise ApiError(404, "no such worker in this team (see `team status`)")
        mm = self._missions().get(rec["id"]) or {}
        if mm.get("status") in FINISHED and is_lead and not rec.get("delivered"):
            rec["delivered"] = True
            self._save()
        return {"id": rec["id"], "n": rec["n"], "agent": rec["agent"], "status": mm.get("status") or "gone",
                "error": mm.get("error") or "", "result": (mm.get("result_text") or "")[:RESULT_CHARS]}

    async def stop_member(self, body: dict) -> dict:
        t = self._caller(body, lead_only=True)
        rid = str(body.get("id") or "")
        rec = next((m for m in t["members"] if m["id"] == rid or str(m["n"]) == rid.lstrip("#")), None)
        if rec is None:
            raise ApiError(404, "no such worker in this team")
        await self.hub.missions.stop(rec["id"])
        self._log(t, f"the lead stopped {rec['agent']} #{rec['n']}")
        return {"stopped": rec["id"]}

    # ------------------------------------------------------------ waking the lead, returning

    def mission_ended(self, mission: dict) -> None:
        """Hook from missions: a lead or a worker finished a run."""
        t, _ = self.team_of(mission.get("id") or "")
        if t is None or t["status"] != "working":
            return
        try:
            self._spawn(self._check(t))
        except RuntimeError:  # no running loop (tests)
            pass

    async def _check(self, t: dict) -> None:
        async with self.lock:
            if t["status"] != "working" or not t.get("lead"):
                return
            members_done = all(self._status(m["id"]) in FINISHED for m in t["members"])
            if not members_done:
                return
            waiting = [m for m in t["members"] if not m.get("delivered")]
            lead_busy = self._active(t["lead"])
            if waiting:
                if t["wakes"] >= MAX_WAKES:
                    self._log(t, f"the lead was woken {MAX_WAKES} times; the team returns now")
                else:
                    await self._wake(t, waiting)
                    return
            elif lead_busy:
                return
            elif self._status(t["lead"]) not in FINISHED:
                return
            elif self._loading(t):  # a model the lead asked for is still coming up: it is told when it is ready
                return
            else:
                lm = self._missions().get(t["lead"]) or {}
                if lm.get("status") == "stopped" and lm.get("error") == "hub restarted" and not t.get("timeup"):
                    lm["error"] = "hub restarted (the team resumed it)"  # once per restart
                    self._log(t, "the hub restarted: resuming the lead")
                    await self.hub.missions.note(t["lead"], {"text": "The hub restarted and stopped your run. Carry on where "
                                                             "you left off: `team status` and `team gpus` show where the team is."})
                    return
        await self._return(t, "the lead finished")

    def _loading(self, t: dict) -> list[dict]:
        mids = {t["lead"]} | {m["id"] for m in t["members"]}
        return [r for r in self.hub.provision.recs.values() if r.get("mission") in mids and r.get("kind") == "llm"
                and r.get("status") not in ("ready", "failed", "no_room", "removed")]

    def model_settled(self, rec: dict) -> None:
        """Hook from provision: a model a team mission asked for is ready, failed or had no room."""
        t, _ = self.team_of(rec.get("mission") or "")
        if t is None or t["status"] != "working" or rec.get("team_told") or rec.get("status") == "removed":
            return
        rec["team_told"] = True
        self._spawn(self._tell_model(t, rec))

    async def _tell_model(self, t: dict, rec: dict) -> None:
        ok = rec.get("status") == "ready"
        self._log(t, f"model {rec.get('hf')} " + (f"ready as {rec.get('role')}" if ok else f"{rec.get('status')}: {short(rec.get('error') or '', 160)}"))
        if self._active(t["lead"]):  # most likely still in `team load`, which prints the same thing
            return
        text = (f"The model you loaded is ready: {rec.get('hf')} on seat {rec.get('role')}. Give it work: team send AGENT \"task\" --model {rec.get('role')}"
                if ok else f"The model you asked for did not come up: {rec.get('hf')} ended {rec.get('status')}: {short(rec.get('error') or '', 300)}. "
                "Pick another one (team fit), or carry on without it.")
        await self.hub.missions.note(t["lead"], {"text": text})

    async def _wake(self, t: dict, rows: list[dict]) -> None:
        ms = self._missions()
        parts = []
        for m in rows:
            mm = ms.get(m["id"]) or {}
            txt = (mm.get("result_text") or "").strip() or f"(no final text; {mm.get('error') or mm.get('status')})"
            more = f"\n[... cut; `team result {m['n']}` gives all of it]" if len(txt) > NOTE_CHARS else ""
            parts.append(f"## {m['agent']} #{m['n']} ({mm.get('status')}): {m['title']}\n{txt[:NOTE_CHARS]}{more}")
            m["delivered"] = True
        t["wakes"] += 1
        left = max(0, round((float(t["deadline"]) - now()) / 60))
        text = (f"Your team is done ({len(rows)} result{'s' if len(rows) != 1 else ''} below, {left} min to the deadline). "
                "Check them and the files in the shared folder. Send follow-up work with `team send` if something is missing "
                "(then end your turn again), or write REPORT.md and finish.\n\n" + "\n\n".join(parts))
        self._log(t, f"woke the lead with {len(rows)} result(s)")
        await self.hub.missions.note(t["lead"], {"text": text})

    async def _return(self, t: dict, why: str) -> None:
        """Bring the box back: models the team added leave, lent seats come back, the owner hears about it."""
        if t["status"] != "working":
            return
        t["status"] = "returning"
        self._log(t, f"returning ({why})")
        mids = {t["lead"]} | {m["id"] for m in t["members"]}
        removed = []
        pv = self.hub.provision
        for rec in list(pv.recs.values()):
            if rec.get("mission") in mids and rec.get("kind") == "llm" and rec.get("status") not in ("removed", "failed", "no_room"):
                rec["cancel"] = True
                try:
                    await pv._unload(rec, "the team returned")
                    removed.append(rec.get("role") or rec.get("hf"))
                except Exception as e:  # noqa: BLE001
                    log.exception("team %s unload %s", t["id"], rec.get("id"))
                    self._log(t, f"could not remove {rec.get('hf')}: {e}")
        if removed:
            self._log(t, f"removed the team's models: {', '.join(map(str, removed))}")
        back = []
        if t["freed"]:
            if removed and not self.hub.cfg.demo:
                await asyncio.sleep(30)  # their GPU memory comes back first
            cur = self._layout_servers()
            have = {s.get("role") for s in cur}
            for s in t.get("layout_before") or []:
                if s.get("role") in t["freed"] and s.get("role") not in have:
                    cur.append(dict(s))
                    back.append(s.get("role"))
            if back:
                self.hub.nirmana._save_layout(cur, f"Team {t['id']}: gave back {', '.join(back)}")
                self._log(t, f"gave back the lent seats: {', '.join(back)} (they start again in a few minutes)")
        lead = self._missions().get(t["lead"]) or {}
        report_p = Path(self.hub.cfg.data_dir) / "team" / t["id"] / "REPORT.md"
        try:
            t["report"] = report_p.read_text("utf-8")[:20000]
        except OSError:
            t["report"] = (lead.get("result_text") or "")[:20000]
        t.update(status="returned", ended=now(), returned={"removed": removed, "restored": back, "why": why})
        self._log(t, "returned")
        done = sum(self._status(m["id"]) == "done" for m in t["members"])
        summary = (lead.get("result_text") or t["report"] or "").strip()[:600]
        try:
            await self.hub.notifier.asend("run_done", f"Team back: {t['title'][:60]}",
                                          f"{done}/{len(t['members'])} tasks done. {summary}")
        except Exception:  # noqa: BLE001
            log.exception("team notify")
        if lead.get("thread_id"):
            try:
                self.hub.talk.add_card(lead["thread_id"], t["lead"], f"Team back: {t['title']}\n\n{summary or '(no summary)'}")
            except Exception:  # noqa: BLE001
                log.exception("team card")

    async def _watch(self) -> None:
        """Deadlines, and teams whose missions all stopped (a hub restart stops every mission)."""
        while True:
            await asyncio.sleep(20)
            for t in list(self.teams.values()):
                if t["status"] != "working" or not t.get("lead"):
                    continue
                try:
                    late = now() - float(t["deadline"])
                    if late > GRACE_S:
                        self._log(t, "the deadline passed long ago: stopping the lead")
                        for mid in [m["id"] for m in t["members"]] + [t["lead"]]:
                            if self._active(mid):
                                await self.hub.missions.stop(mid)
                        await self._return(t, "deadline")
                        continue
                    if late > 0 and not t.get("timeup"):
                        t["timeup"] = True
                        stopped = []
                        for m in t["members"]:
                            if self._active(m["id"]):
                                await self.hub.missions.stop(m["id"])
                                stopped.append(f"{m['agent']} #{m['n']}")
                        self._log(t, "deadline: " + (f"stopped {', '.join(stopped)}; " if stopped else "") + "asking the lead for the report")
                        for m in t["members"]:
                            m["delivered"] = True
                        await self.hub.missions.note(t["lead"], {"text": "TIME IS UP. Do not send more work. Write REPORT.md in the "
                                                                 "shared folder from what the team has now (say what is unfinished), then finish."})
                        continue
                    if not self._active(t["lead"]) and not any(self._active(m["id"]) for m in t["members"]):
                        await self._check(t)
                except Exception:  # noqa: BLE001
                    log.exception("team watch %s", t.get("id"))


def add_routes(router, hub_of, body_of) -> None:
    def tm(request) -> Team:
        return hub_of(request).team

    async def listing(request):
        return web.json_response(tm(request).listing())

    async def create(request):
        return web.json_response(await tm(request).create(await body_of(request)))

    async def one(request):
        t = tm(request)
        return web.json_response(t.public(t.get(request.match_info["tid"])))

    async def stop(request):
        return web.json_response(await tm(request).stop(request.match_info["tid"]))

    async def agent(request):
        t, op = tm(request), request.match_info["op"]
        body = await body_of(request) if request.method == "POST" else dict(request.query)
        if op == "gpus":
            return web.json_response(t.gpus(body))
        if op == "fit":
            return web.json_response(await t.fit(body))
        if op == "free":
            return web.json_response(await t.free(body))
        if op == "send":
            return web.json_response(await t.send(body))
        if op == "status":
            return web.json_response(t.status(body))
        if op == "result":
            return web.json_response(t.result(body))
        if op == "stop":
            return web.json_response(await t.stop_member(body))
        raise ApiError(404, "no such team command")

    router.add_get("/api/team/agent/{op}", agent)  # before /api/team/{tid}/stop: "agent/stop" would match it
    router.add_post("/api/team/agent/{op}", agent)
    router.add_get("/api/team", listing)
    router.add_post("/api/team", create)
    router.add_get("/api/team/{tid}", one)
    router.add_post("/api/team/{tid}/stop", stop)
