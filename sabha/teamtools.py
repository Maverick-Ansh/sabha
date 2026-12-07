"""`team`: the lead agent's command to run a team while the owner is away (sabha/team.py, PROTOCOL.md section 30).

  team gpus                          each GPU: real free memory, the models on it, which seats are lent to the team
  team fit OWNER/NAME [--ctx N]      would this language model fit here, GPU by GPU
  team free ROLE                     take a lent seat's model off its GPU (it comes back when the team returns)
  team load OWNER/NAME [--why T]     load a language model into free room, wait until tested, print its SEAT (m3, ...)
  team send AGENT "task" [--model ROLE] [--title T]
                                     start a worker: AGENT is a name (Scout, Builder, ...), ROLE a seat (deep, reader, m3)
  team status                        every worker: running or finished, and the start of its result
  team wait [--timeout S]            wait (at most 600 s) until every worker has finished, then show the results
  team result N                      worker N's whole final text
  team stop N                        stop worker N

`models find WORDS --kind llm` (sabha/modeltools.py) searches Hugging Face for candidates.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

from .modeltools import hub as _hub


def hub(method: str, path: str, body: dict | None = None, timeout: float = 200):
    try:
        return _hub(method, path, body, timeout=timeout)
    except SystemExit as e:
        raise SystemExit(str(e).replace("models:", "team:", 1)) from None


def me() -> str:
    mid = os.environ.get("SABHA_MISSION", "")
    if not mid:
        raise SystemExit("team: SABHA_MISSION is not set (this command runs inside a Sabha team mission)")
    return mid


def cmd_gpus(_a) -> int:
    d = hub("GET", f"/api/team/agent/gpus?mission={me()}")
    for g in d["gpus"]:
        free = f"{g['free_gb']} GB really free" if g.get("free_gb") is not None else "free memory unknown"
        print(f"GPU {g['index']} {g.get('name') or ''}: {g['total_gb']} GB, {free}, layout room {int(g['layout_share_free'] * 100)}%")
        for s in g["seats"] or []:
            tags = [s["status"]] + (["LENT TO YOU: `team free " + s["role"] + "` takes it off"] if s.get("lent") else []) \
                + (["added by an agent"] if s.get("added_by_agent") else [])
            print(f"   {s['role']:7} {s.get('label') or s.get('hf')}  ctx {s.get('ctx')}  ({', '.join(tags)})")
        if not g["seats"]:
            print("   (empty: room for a model)")
    if d.get("freed"):
        print(f"Taken off by the team (they come back when it returns): {', '.join(d['freed'])}")
    return 0


def cmd_fit(a) -> int:
    d = hub("POST", "/api/team/agent/fit", {"mission": me(), "hf": a.hf, "ctx": a.ctx})
    print(f"{d['hf']}: {d.get('weights_gb') or '?'} GB of weights")
    for o in d["options"]:
        print(f"  GPU {','.join(map(str, o['gpus'])):4} fits: {o['fits']:5} ctx up to {o.get('ctx_fit') or 0:,}  {o.get('why') or ''}"[:220])
    if not any(o["fits"] != "no" for o in d["options"]):
        print("No GPU has room. If a seat is lent to you, `team free ROLE` makes room; or pick a smaller model.")
    else:
        print(f"To load it: models add {d['hf']} --kind llm --why \"...\"")
    return 0


def cmd_free(a) -> int:
    print(f"Taking {a.role} off its GPU (waiting until the memory is really free)...", flush=True)
    d = hub("POST", "/api/team/agent/free", {"mission": me(), "role": a.role}, timeout=300)
    print(d.get("note") or f"{a.role} is off")
    for g in d.get("gpus") or []:
        print(f"  GPU {g['index']}: {g.get('free_gb')} GB really free, seats: {', '.join(s['role'] for s in g['seats']) or 'none'}")
    return 0


def cmd_load(a) -> int:
    """Load a language model into free room (sabha/provision.py sizes, places, starts and tests it), then print its seat."""
    hf = a.hf.strip().strip("/")
    if hf.startswith("https://huggingface.co/"):
        hf = hf[len("https://huggingface.co/"):].strip("/")
    rec = hub("POST", "/api/provision", {"hf": hf, "kind": "llm", "why": a.why or "", "mission": me(),
                                         "by": os.environ.get("SABHA_AGENT_NAME") or "lead"})
    print(f"Loading {hf} (the hub sizes it, places it on a GPU with room, starts it and tests it; a model new to the box "
          "takes 5 to 15 minutes)...", flush=True)
    seen, end = 0, time.time() + min(max(a.wait, 60), 2400)
    while True:
        for s in (rec.get("steps") or [])[seen:]:
            print(f"  . {s['text']}", flush=True)
        seen = len(rec.get("steps") or [])
        if rec["status"] in ("ready", "failed", "no_room", "removed"):
            break
        if time.time() > end:
            print(f"Still {rec['status']}. It carries on by itself: run `team load {hf}` again later to see it (it does not load twice).")
            return 0
        time.sleep(5)
        rec = hub("GET", f"/api/provision/{rec['id']}")
    if rec["status"] == "ready":
        print(f"\nREADY. Seat name: {rec['role']} (GPU {','.join(map(str, rec.get('gpus') or []))}).\n"
              f"Give it work: team send AGENT \"task\" --model {rec['role']}")
        return 0
    print(f"\n{rec['status'].upper()}: {rec.get('error') or ''}")
    if rec["status"] == "no_room":
        print("Make room: `team free ROLE` (a seat lent to you), or pick a smaller model (`team fit OWNER/NAME`).")
    return 1


def cmd_send(a) -> int:
    if "/" in (a.model or ""):  # a Hugging Face id where a seat name belongs: the model was never loaded
        raise SystemExit(f"team: {a.model} is not loaded, so it has no seat yet. Load it first:\n"
                         f"  team load {a.model} --why \"...\"\n"
                         "It waits until the model is tested and ready (a new model takes 5 to 15 minutes) and prints its "
                         "seat name (m3, m4, ...). Then: team send AGENT \"task\" --model m3")
    task = a.task if a.task != "-" else sys.stdin.read()
    d = hub("POST", "/api/team/agent/send", {"mission": me(), "agent": a.agent, "task": task, "model": a.model or "", "title": a.title or ""})
    s = d["sent"]
    print(f"Sent {s['agent']} #{s['n']}" + (f" on {s['model']}" if s.get("model") else "") + f": {s['title']}  (mission {d['mission']})")
    return 0


def _rows(d: dict) -> None:
    for m in d["members"]:
        print(f"#{m['n']} {m['agent']:8} {m['status'].upper():8} {m.get('model') or '':7} {m['secs']:5}s  {m['title']}")
        if m.get("error"):
            print(f"     error: {m['error'][:200]}")
        if m["status"] in ("done", "failed", "stopped") and m.get("result"):
            print(f"     {m['result'][:300].replace(chr(10), ' ')}")


def cmd_status(_a) -> int:
    d = hub("GET", f"/api/team/agent/status?mission={me()}")
    print(f"Team {d['team']} ({d['status']}), led by {d['lead']}, {max(0, d['left_s']) // 60} min to the deadline. Folder: {d['folder']}")
    if not d["members"]:
        print("No worker sent yet: `team send AGENT \"task\"`.")
    _rows(d)
    return 0


def cmd_wait(a) -> int:
    end = time.time() + min(max(a.timeout, 10), 600)
    while True:
        d = hub("GET", f"/api/team/agent/status?mission={me()}")
        busy = [m for m in d["members"] if m["status"] not in ("done", "failed", "stopped")]
        if not busy or time.time() >= end:
            break
        time.sleep(10)
    _rows(d)
    if busy:
        print(f"{len(busy)} still working. End your turn (the hub wakes you when all are done) or wait again.")
    else:
        print("All finished. `team result N` gives a worker's whole text.")
    return 0


def cmd_result(a) -> int:
    d = hub("POST", "/api/team/agent/result", {"mission": me(), "id": a.id})
    print(f"#{d['n']} {d['agent']} ({d['status']})" + (f" error: {d['error']}" if d.get("error") else ""))
    print(d.get("result") or "(no final text)")
    return 0


def cmd_stop(a) -> int:
    hub("POST", "/api/team/agent/stop", {"mission": me(), "id": a.id})
    print(f"Stopped worker {a.id}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="team", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("gpus")
    p = sub.add_parser("fit")
    p.add_argument("hf")
    p.add_argument("--ctx", type=int, default=16384)
    p.add_argument("--kind", default="llm", help=argparse.SUPPRESS)  # agents type it by habit from `models`; fit is llm only
    p = sub.add_parser("free")
    p.add_argument("role")
    p = sub.add_parser("load", help='team load OWNER/NAME [--why TEXT]: load a language model, print its seat')
    p.add_argument("hf")
    p.add_argument("--why", default="")
    p.add_argument("--kind", default="llm", help=argparse.SUPPRESS)
    p.add_argument("--wait", type=int, default=2400)
    p = sub.add_parser("send", help='team send AGENT "task" [--model ROLE] [--title T]  (task "-" reads it from stdin)')
    p.add_argument("agent")
    p.add_argument("task")
    p.add_argument("--model", default="")
    p.add_argument("--title", default="")
    sub.add_parser("status")
    p = sub.add_parser("wait")
    p.add_argument("--timeout", type=int, default=300)
    p = sub.add_parser("result")
    p.add_argument("id")
    p = sub.add_parser("stop")
    p.add_argument("id")
    a = ap.parse_args(argv)
    fn = {"gpus": cmd_gpus, "fit": cmd_fit, "free": cmd_free, "load": cmd_load, "send": cmd_send, "status": cmd_status,
          "wait": cmd_wait, "result": cmd_result, "stop": cmd_stop}.get(a.cmd or "status")
    return fn(a)


if __name__ == "__main__":
    sys.exit(main())
