"""Provisioning tests (sabha/provision.py, sabha/modeltools.py), run on the box: a demo hub with a token.

  1. tokens: the agents' token opens /api/provision and nothing else; download links take ?token=
  2. llm (demo layout): sized from Hugging Face, placed on a GPU, loaded, "ready", then removed again
  3. tool, for real: a small sentiment model found, downloaded, self-tested in its own process, then run by the
     `models` command over a few texts and over a CSV column (as an agent would)
  4. refusals: a chat model as a tool, a repo that does not exist
Run: python3 tests/test_provision.py
"""
import json
import os
import shutil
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
TOKEN = "test-owner-token-123"
SENTIMENT = "distilbert/distilbert-base-uncased-finetuned-sst-2-english"


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name, flush=True)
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
    tmp = Path(tempfile.mkdtemp(prefix="sabha-prov-"))
    port = 8798
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    for k in ("SABHA_DRIVE", "SABHA_HUB", "SABHA_AGENT_TOKEN"):
        env.pop(k, None)
    proc = subprocess.Popen([sys.executable, "-m", "sabha", "--demo", "--token", TOKEN, "--port", str(port), "--data", str(tmp / "data")],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=open(tmp / "hub.log", "w"))

    def call(method, path, body=None, tok=TOKEN, query_token=False):
        url = base + path + (("&" if "?" in path else "?") + "token=" + tok if query_token else "")
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({} if query_token else {"Authorization": "Bearer " + tok})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"null")
            except ValueError:
                return e.code, None

    def up():
        try:
            return call("GET", "/api/state")[0] == 200
        except Exception:  # noqa: BLE001
            return False

    try:
        check("hub up", bool(wait(up, 40)))
        agent = agent_token(TOKEN)
        # 1. tokens
        check("agent token opens /api/provision", call("GET", "/api/provision", tok=agent)[0] == 200)
        check("agent token does not open /api/state", call("GET", "/api/state", tok=agent)[0] == 401)
        check("agent token cannot delete agents", call("DELETE", "/api/agents/x", tok=agent)[0] == 401)
        check("owner token still opens everything", call("GET", "/api/state")[0] == 200)
        st, _ = call("GET", "/api/drive/file/nothing.csv", query_token=True)
        check(f"download link takes ?token= ({st})", st == 404)
        st, _ = call("GET", "/api/voice/listen/ls_none/audio", query_token=True)
        check(f"Listen audio link takes ?token= ({st})", st == 404)
        check("?token= is not accepted on other paths", call("GET", "/api/state", query_token=True)[0] == 401)

        # 2. llm in the demo layout
        st, rec = call("POST", "/api/provision", {"hf": "Qwen/Qwen2.5-0.5B-Instruct", "kind": "llm", "why": "test", "by": "tester"}, tok=agent)
        check(f"llm asked for ({st})", st == 201 and rec["status"] in ("queued", "sizing"))
        done = wait(lambda: (lambda r: r if r["status"] in ("ready", "failed", "no_room") else None)(call("GET", f"/api/provision/{rec['id']}", tok=agent)[1]), 120)
        check(f"llm placed and ready in the demo layout ({done and done['status']}: {done and done.get('error')})", bool(done) and done["status"] == "ready" and done.get("role"))
        if done and done.get("role"):
            served = call("GET", "/api/provision", tok=agent)[1]["served"]
            check("the new server is in the layout, marked as added by an agent", any(s["role"] == done["role"] and s["added_by_agent"] for s in served))
            st, again = call("POST", "/api/provision", {"hf": "Qwen/Qwen2.5-0.5B-Instruct", "kind": "llm"}, tok=agent)
            check("asking again returns the same model, no second load", again["id"] == rec["id"])
            call("DELETE", f"/api/provision/{rec['id']}", tok=agent)
            served = call("GET", "/api/provision", tok=agent)[1]["served"]
            check("removed: the server left the layout", not any(s["role"] == done["role"] for s in served))
        st, big = call("POST", "/api/provision", {"hf": "Qwen/Qwen2.5-72B-Instruct", "kind": "llm"}, tok=agent)
        r = wait(lambda: (lambda x: x if x["status"] in ("ready", "failed", "no_room") else None)(call("GET", f"/api/provision/{big['id']}", tok=agent)[1]), 120)
        check(f"a 72B model gets no room, with the reason ({r and r['status']})", bool(r) and r["status"] == "no_room" and "too big" in r["error"])

        # 4. refusals
        st, bad = call("POST", "/api/provision", {"hf": "openai-community/gpt2", "kind": "tool"}, tok=agent)
        r = wait(lambda: (lambda x: x if x["status"] in ("ready", "failed") else None)(call("GET", f"/api/provision/{bad['id']}", tok=agent)[1]), 60)
        check("a chat model is refused as a tool, with the reason", bool(r) and r["status"] == "failed" and "--kind llm" in r["error"])
        st, none = call("POST", "/api/provision", {"hf": "nobody-here/no-such-model-xyz", "kind": "tool"}, tok=agent)
        r = wait(lambda: (lambda x: x if x["status"] in ("ready", "failed") else None)(call("GET", f"/api/provision/{none['id']}", tok=agent)[1]), 60)
        check(f"a missing repo fails cleanly ({r and r['error'][:60]})", bool(r) and r["status"] == "failed")
        st, _ = call("POST", "/api/provision", {"hf": "not a model id"}, tok=agent)
        check("a bad id is refused at once", st == 400)

        # 3. a real tool model, through the agents' command
        aenv = dict(env, SABHA_HUB=base, SABHA_AGENT_TOKEN=agent, SABHA_AGENT_NAME="Tester")

        def models(*args, timeout=1200):
            p = subprocess.run([sys.executable, "-m", "sabha.modeltools", *args], cwd=str(tmp), env=aenv, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout + p.stderr

        rc, out = models("find", "sentiment", "--task", "text-classification", timeout=120)
        check("models find lists sentiment models", rc == 0 and "text-classification" in out)
        rc, out = models("add", SENTIMENT, "--why", "sentiment of memo lines")
        print(out[-900:])
        check("models add: downloaded, self-tested, ready", rc == 0 and "READY" in out)
        rc, out = models("run", SENTIMENT, "--text", "Great quarter, margins up.", "--text", "Terrible results, we lost money.")
        print(out[-500:])
        check("models run on two texts: one positive, one negative", rc == 0 and "POSITIVE" in out and "NEGATIVE" in out)
        (tmp / "memos.csv").write_text("id,memo\n1,Excellent service and fast delivery\n2,Invoice was wrong and late again\n3,Very happy with the vendor\n")
        rc, out = models("run", SENTIMENT, "--file", str(tmp / "memos.csv"), "--column", "memo", "--out", "out/memos_sentiment.csv")
        written = tmp / "out" / "memos_sentiment.csv"
        check("models run over a CSV column writes every row with its label", rc == 0 and written.exists() and written.read_text().count("\n") == 4
              and "model_label" in written.read_text())
        rc, out = models("run", "someone/not-added", "--text", "x")
        check("models run refuses a model that was not added and tested", rc != 0 and "models add" in out)
        rc, out = models()
        check("models lists the added model", rc == 0 and SENTIMENT in out)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if FAILED:
            print("--- hub log tail ---")
            print((tmp / "hub.log").read_text(errors="replace")[-2500:])
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(FAILED)} FAILED: {FAILED}" if FAILED else "\nALL PASSED")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
