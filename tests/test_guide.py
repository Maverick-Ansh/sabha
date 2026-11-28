"""The guide (sabha/guide.py), end to end on this machine: a hub and a fake streaming OpenAI server as the deep and
reader models. A report is opened as parts; the walkthrough plan, the predicted questions, a streamed answer with
citations, a "take me to" answer that sends the reader to a part (GO), the folding of older turns into a summary,
the memory kept for the next visit, and the recorded exchanges are all checked.
Run: python tests/test_guide.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TOK, PORT, FAKE = "tok-g", 8823, 9133
fails = []
seen_systems = []


def check(what, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + what + (f"  -- {extra}" if not ok and extra else ""), flush=True)
    if not ok:
        fails.append(what)


def call(method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + TOK, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def stream(body):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/guide/ask", method="POST", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + TOK, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return [json.loads(x) for x in r.read().decode().splitlines() if x.strip()]


def wait(fn, secs):
    t0 = time.time()
    while time.time() - t0 < secs:
        try:
            v = fn()
            if v:
                return v
        except Exception:
            pass
        time.sleep(0.4)
    return None


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"data":[{"id":"fake"}]}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sysmsg = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
        user = body["messages"][-1]["content"]
        seen_systems.append(sysmsg[:40])
        if "plan a guided walkthrough" in sysmsg:
            text = json.dumps({"intro": "Answer first, then the evidence.", "stops": [
                {"chunk": "c01", "title": "The answer", "why": "What the run concluded.", "mark": "small routers cut cost by half",
                 "ask": ["Why half?", "Which models?"]},
                {"chunk": "c03", "title": "The router result", "why": "The number behind it.", "mark": "this text is not in the part",
                 "ask": ["How was it measured?"]},
                {"chunk": "c99", "title": "A part that does not exist", "why": "", "mark": "", "ask": []},
                {"chunk": "c04", "title": "Still open", "why": "Before you act.", "mark": "nobody tested long tasks", "ask": []}]})
        elif "3 questions" in sysmsg:
            text = '```json\n["What is a router here?", "How was cost counted?", "Does it hold at 4B?"]\n```'
        elif "Fold this reading session" in sysmsg:
            text = "The reader asked about routers and cost; shown [c03]."
        elif "take me" in user.lower():
            text = "GO c04\nThat part lists what is still open: nobody tested long tasks [c04]."
        else:
            text = "Routing halves the cost at equal accuracy [c03], which is why the answer is confident [c01]."
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        for i in range(0, len(text), 7):
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': text[i:i + 7]}}]})}\n\n".encode())
        self.wfile.write(f"data: {json.dumps({'choices': [], 'usage': {'completion_tokens': 30, 'prompt_tokens': 400}})}\n\ndata: [DONE]\n\n".encode())


CHUNKS = [
    {"id": "c01", "sec": "The answer", "head": "", "text": "Yes: small routers cut cost by half at equal accuracy. Confidence: high, because three papers agree."},
    {"id": "c02", "sec": "Key findings", "head": "Routing works", "text": "A learned router sends easy tasks to a 4B model and hard ones to a 70B model."},
    {"id": "c03", "sec": "Key findings", "head": "Cost", "text": "Routing halves the cost of agent benchmarks with no loss of accuracy on hard tasks."},
    {"id": "c04", "sec": "What is still open", "head": "", "text": "Nobody tested long tasks over many hours; the routers were trained on one benchmark."},
    {"id": "c05", "sec": "The papers", "head": "2501.00001 RouteLLM", "text": "Architecture: a BERT classifier over the prompt. Results: 50% cost at 95% quality."},
]


def main():
    tmp = tempfile.mkdtemp(prefix="sabha_g_")
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE), Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    data = os.path.join(tmp, "d")
    hub = subprocess.Popen([sys.executable, "-m", "sabha", "--port", str(PORT), "--data", data, "--tunnel", "none"],
                           cwd=ROOT, env=dict(os.environ, SABHA_TOKEN=TOK), stdout=open(os.path.join(tmp, "hub.log"), "wb"),
                           stderr=subprocess.STDOUT)
    try:
        wait(lambda: call("GET", "/api/state"), 30)
        for name, served in (("Fake 9B", "deep"), ("Fake 4B", "reader")):
            m = call("POST", "/api/models", {"name": name, "kind": "chat", "base_url": f"http://127.0.0.1:{FAKE}/v1", "served_name": served})
            wait(lambda: [x for x in call("GET", "/api/state")["models"] if x["id"] == m["id"] and x["status"] == "ready"], 20)

        o = call("POST", "/api/guide/open", {"key": "research-001-test", "title": "Routers", "question": "Do routers save cost?", "chunks": CHUNKS})
        check("open: a session, every part with an importance and a gist", o["sid"] and len(o["parts"]) == 5
              and {p["id"]: p["imp"] for p in o["parts"]}["c05"] == 1 and o["parts"][0]["gist"], json.dumps(o)[:300])
        sid = o["sid"]

        p = call("POST", "/api/guide/plan", {"sid": sid})
        stops = p["plan"]["stops"]
        check("plan: the model's stops, unknown parts dropped", [s["chunk"] for s in stops] == ["c01", "c03", "c04"], json.dumps(p)[:400])
        check("plan: a mark the part does not contain is replaced by the part's own words",
              stops[1]["mark"].lower() in CHUNKS[2]["text"].lower() and stops[0]["mark"] == "small routers cut cost by half", json.dumps(stops)[:300])
        check("plan: parts on the tour are must-read", {x["id"]: x["imp"] for x in p["parts"]}["c03"] == 3)

        q = call("POST", "/api/guide/predict", {"sid": sid, "chunk": "c03", "read": ["c01", "c02"]})
        check("predict: three questions from a fenced JSON reply", q["questions"] == ["What is a router here?", "How was cost counted?", "Does it hold at 4B?"], json.dumps(q))
        q2 = call("POST", "/api/guide/predict", {"sid": sid, "chunk": "c03"})
        check("predict: the second time comes from the cache", q2["cached"] is True)

        ev = stream({"sid": sid, "q": "Why is the answer so confident?", "visible": ["c01"], "read": ["c03"]})
        kinds = [e["t"] for e in ev]
        text = "".join(e.get("s", "") for e in ev if e["t"] == "text")
        ctx = ev[0]
        check("ask: ctx first, text streamed, done last", kinds[0] == "ctx" and "text" in kinds and kinds[-1] == "done", str(kinds))
        check("ask: on-screen part goes in, read parts counted", "c01" in ctx["parts"] and ctx["read"] == 3, json.dumps(ctx))
        check("ask: citations come back in order", ev[-1]["cites"] == ["c03", "c01"] and "halves the cost" in text, json.dumps(ev[-1]))

        ev = stream({"sid": sid, "q": "Take me to what is still open", "visible": ["c01"]})
        gos = [e for e in ev if e["t"] == "go"]
        text = "".join(e.get("s", "") for e in ev if e["t"] == "text")
        check("ask: 'take me to' sends the reader there (GO) and the GO line is not shown", gos and gos[0]["chunk"] == "c04"
              and not text.lstrip().upper().startswith("GO") and "still open" in text, json.dumps(ev)[:400])

        for i in range(5):
            stream({"sid": sid, "q": f"Question number {i} about cost?", "visible": ["c03"]})
        mem = wait(lambda: (lambda d: d if d.get("summary") else None)(json.load(open(os.path.join(data, "guide", "research-001-test.json")))), 20)
        check("memory: older turns folded into a summary by the reader model", bool(mem) and "routers" in mem["summary"].lower()
              and mem["folded"] >= 2, json.dumps(mem or {})[:300])
        check("memory: every turn kept on disk", bool(mem) and len(mem["turns"]) == 7)

        o2 = call("POST", "/api/guide/open", {"key": "research-001-test", "title": "Routers", "question": "Do routers save cost?", "chunks": CHUNKS})
        check("next visit: the plan, the turns and what was read come back", o2["plan"] and len(o2["turns"]) == 7
              and {"c01", "c02", "c03"} <= set(o2["read"]) and o2["summary"] is True, json.dumps({k: o2[k] for k in ("read", "summary")}))

        xs = call("GET", "/api/exchanges/guide/research-001-test")
        steps = {r["step"] for r in xs["rows"]}
        check("exchanges: plan, predict, answer and fold are recorded", {"plan", "predict", "answer", "fold"} <= steps, str(steps))
        try:
            call("POST", "/api/guide/predict", {"sid": "nope", "chunk": "c01"})
            check("unknown session refused", False)
        except urllib.error.HTTPError as e:
            check("unknown session refused (404)", e.code == 404)
    finally:
        hub.terminate()
        try:
            hub.wait(10)
        except subprocess.TimeoutExpired:
            hub.kill()
        fake.shutdown()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
