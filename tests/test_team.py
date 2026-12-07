"""Team tests (sabha/team.py, sabha/teamtools.py), on a demo hub with mock agents and a fake two-GPU layout.

  1. tokens: the agents' token opens /api/team/agent/* and not the owner's /api/team
  2. start: a team with the reader seat lent; the lead mission works in the shared team folder
  3. the lead's commands through the real `team` CLI: gpus, free (lent seat only), send (lead only), status
  4. the loop: workers finish -> the hub wakes the lead with their results -> the lead finishes -> the team returns
     by itself and the lent seat is back in the layout exactly as before
  5. the owner calls a second team back early
Run: python3 tests/test_team.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sabha.provision import agent_token  # noqa: E402

FAILED = []
TOKEN = "test-owner-token-team"
LAYOUT = {"servers": [
    {"role": "deep", "hf": "cyankiwi/Qwen3.5-9B-AWQ-4bit", "label": "Qwen3.5 9B (4-bit)", "gpus": [0], "tp": 1, "util": 0.9, "ctx": 32768, "port": 8001},
    {"role": "reader", "hf": "Qwen/Qwen3.5-4B", "label": "Qwen3.5 4B", "gpus": [1], "tp": 1, "util": 0.9, "ctx": 32768, "port": 8002}],
    "by": "test", "ts": 0}


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra and not ok else ""), flush=True)
    if not ok:
        FAILED.append(name)


def wait(fn, secs, step=1.0):
    t0 = time.time()
    while time.time() - t0 < secs:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="sabha-team-"))
    data = tmp / "data"
    (data / "run").mkdir(parents=True)
    (data / "run" / "layout.json").write_text(json.dumps(LAYOUT))
    port = 8797
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, PYTHONPATH=str(ROOT), SABHA_MOCK_SPEED="2"  # a lead run lasts ~30 s: the test plays the lead inside it, as a real lead would)
    for k in ("SABHA_DRIVE", "SABHA_HUB", "SABHA_AGENT_TOKEN", "SABHA_MISSION"):
        env.pop(k, None)
    proc = subprocess.Popen([sys.executable, "-m", "sabha", "--demo", "--token", TOKEN, "--port", str(port), "--data", str(data)],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=open(tmp / "hub.log", "w"))

    def call(method, path, body=None, tok=TOKEN):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
        except (urllib.error.URLError, ConnectionError):  # the hub is still starting
            return 0, {}

    def cli(mission, *args):
        e = dict(env, SABHA_HUB=base, SABHA_AGENT_TOKEN=agent_token(TOKEN), SABHA_MISSION=mission)
        r = subprocess.run([sys.executable, "-m", "sabha.teamtools", *args], cwd=str(ROOT), env=e, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    def team(tid):
        return call("GET", f"/api/team/{tid}")[1]

    try:
        check("hub up", wait(lambda: call("GET", "/api/state")[0] == 200, 60) is not None)
        atok = agent_token(TOKEN)

        # 1. tokens
        check("agent token cannot start a team", call("POST", "/api/team", {"goal": "x"}, tok=atok)[0] == 401)
        check("agent token cannot list teams", call("GET", "/api/team", tok=atok)[0] == 401)
        check("agent token opens /api/team/agent/gpus", call("GET", "/api/team/agent/gpus?mission=none", tok=atok)[0] == 200)

        # 2. start
        st, bad = call("POST", "/api/team", {"goal": "x", "lend": ["nope"]})
        check("lending a seat that is not there is refused", st == 400, bad)
        st, t = call("POST", "/api/team", {"goal": "Compare two sorting ideas and write a short note.", "hours": 1, "lend": ["reader"]})
        check("team started", st == 200 and t.get("lead") and t["status"] == "working", t)
        tid, lead = t["id"], t["lead"]
        st, s = call("GET", "/api/state")
        ms = {m["id"]: m for m in s.get("missions") or []}
        check("lead mission works in the shared team folder", (ms.get(lead) or {}).get("workspace") == f"team/{tid}", ms.get(lead))
        check("lead brief carries the goal and the team commands", "Compare two sorting ideas" in (ms.get(lead) or {}).get("prompt", "")
              and "team send" in (ms.get(lead) or {}).get("prompt", ""))

        # 3. the lead's commands, through the CLI
        rc, out = cli(lead, "gpus")
        check("team gpus shows both GPUs and the lent seat", rc == 0 and "GPU 0" in out and "GPU 1" in out and "LENT TO YOU" in out, out)
        rc, out = cli(lead, "free", "deep")
        check("team free refuses a seat that is not lent", rc != 0 and "not lent" in out, out)
        rc, out = cli(lead, "free", "reader")
        check("team free takes the lent seat off", rc == 0, out)
        lay = json.loads((data / "run" / "layout.json").read_text())
        check("reader left the layout", [s["role"] for s in lay["servers"]] == ["deep"], lay)
        rc, out = cli(lead, "send", "Critic", "Check the ideas", "--model", "Qwen/Qwen3.5-0.8B")
        check("an OWNER/NAME as --model says to load it first", rc != 0 and "team load Qwen/Qwen3.5-0.8B" in out, out)
        rc, out = cli(lead, "load", "Qwen/Qwen3.5-0.8B", "--why", "test", "--wait", "300")
        check("team load loads a model into the freed room and prints its seat", rc == 0 and "Seat name: m3" in out, out)
        t = team(tid)
        check("the team waited for the model instead of returning", t["status"] == "working", t.get("log"))
        rc, out = cli(lead, "send", "Scout", "Find two sorting ideas and write scout-1/ideas.md", "--title", "ideas")
        check("team send starts a worker", rc == 0 and "Sent Scout #1" in out, out)
        rc, out = cli(lead, "send", "Critic", "Check the ideas", "--model", "m3")
        check("team send on the loaded seat", rc == 0 and "Sent Critic #2 on m3" in out, out)
        rc, out = cli(lead, "send", "Builder", "x", "--model", "reader")
        check("team send refuses a seat that was taken off", rc != 0, out)
        t = team(tid)
        worker = t["members"][0]["id"]
        rc, out = cli(worker, "send", "Scout", "more")
        check("a worker cannot send work", rc != 0 and "only the lead" in out, out)
        check("workers share the team folder", (call("GET", "/api/state")[1].get("missions") and
               {m["id"]: m for m in call("GET", "/api/state")[1]["missions"]}[worker]["workspace"] == f"team/{tid}"))
        rc, out = cli(lead, "status")
        check("team status lists the workers", rc == 0 and "#1 Scout" in out and "#2 Critic" in out, out)

        # 4. the loop
        woke = wait(lambda: team(tid)["wakes"] >= 1, 240, 2)
        check("all workers done -> the lead is woken with their results", bool(woke), team(tid).get("log"))
        st, s = call("GET", "/api/state")
        lm = {m["id"]: m for m in s["missions"]}[lead]
        check("the wake note carries each worker's result", any("Scout #1" in n["text"] and "Critic #2" in n["text"] for n in lm.get("notes") or []))
        back = wait(lambda: team(tid)["status"] == "returned", 240, 2)
        t = team(tid)
        check("the team returned by itself after the lead finished", bool(back), t.get("log"))
        lay = json.loads((data / "run" / "layout.json").read_text())
        rd = next((s for s in lay["servers"] if s["role"] == "reader"), None)
        check("the lent seat is back exactly as it was", rd is not None and rd["hf"] == "Qwen/Qwen3.5-4B" and rd["gpus"] == [1] and rd["port"] == 8002, lay)
        check("return record says what came back", t.get("returned", {}).get("restored") == ["reader"], t.get("returned"))
        check("the model the team loaded left", "m3" in (t.get("returned", {}).get("removed") or [])
              and sorted(s["role"] for s in lay["servers"]) == ["deep", "reader"], (t.get("returned"), lay))
        rc, out = cli(lead, "send", "Scout", "late")
        check("a returned team takes no more work", rc != 0, out)

        # 5. owner calls a team back
        st, t2 = call("POST", "/api/team", {"goal": "Long job", "hours": 2})
        rc, out = cli(t2["lead"], "send", "Scout", "long task")
        st, r2 = call("POST", f"/api/team/{t2['id']}/stop")
        check("owner calls the team back", st == 200 and r2["status"] == "returned", r2)
        st, lst = call("GET", "/api/team")
        check("team list has both teams", st == 200 and len(lst["teams"]) == 2)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if FAILED:
        print("hub log tail:\n" + (tmp / "hub.log").read_text()[-3000:])
        print(f"FAILED {len(FAILED)}: {FAILED}")
        sys.exit(1)
    print("ALL PASSED")


if __name__ == "__main__":
    main()
