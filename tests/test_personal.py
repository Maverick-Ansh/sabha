"""Personal agent skeleton tests (sabha/personal/), on a demo hub. Nothing leaves the box: SMTP and Twilio point at
hosts that refuse, and the calendar is a local .ics file.

  1. calendar: one-off, all-day and weekly (BYDAY) events from an iCal feed, in the owner's time zone
  2. the hub: connectors report what is missing and how to set it up; settings round-trip without leaking secrets
  3. approvals: email / call / invitation to someone else WAIT; deny and approve (a refused SMTP send ends 'failed');
     to the owner nothing waits; contacts resolve names to addresses
  4. phone: TwiML for a message and a conversation turn; Twilio's signature check
  5. the personal chat: a message reaches the Personal Talk thread and comes back with a reply
Run: python3 tests/test_personal.py
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sabha.personal import agenda, phone  # noqa: E402

FAILED = []
TOKEN = "test-owner-token-personal"
TZ = "Asia/Kolkata"


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{str(extra)[:400]}]" if extra and not ok else ""), flush=True)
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


def ics_file(tmp: Path) -> str:
    tz = ZoneInfo(TZ)
    today = dt.datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    t10 = (today + dt.timedelta(hours=10)).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    t11 = (today + dt.timedelta(hours=11)).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    old = today - dt.timedelta(days=28)
    tomorrow = today + dt.timedelta(days=1)
    text = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "BEGIN:VEVENT", "UID:a", f"DTSTART:{t10}", f"DTEND:{t11}", "SUMMARY:Lab review\\, with Prof", "LOCATION:SJT 501", "END:VEVENT",
        "BEGIN:VEVENT", "UID:b", f"DTSTART;TZID={TZ}:{old:%Y%m%d}T090000", f"DTEND;TZID={TZ}:{old:%Y%m%d}T095000",
        " ".join(["RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"]), "SUMMARY:VLSI lecture", "END:VEVENT",
        "BEGIN:VEVENT", "UID:c", f"DTSTART;VALUE=DATE:{tomorrow:%Y%m%d}", f"DTEND;VALUE=DATE:{tomorrow + dt.timedelta(days=1):%Y%m%d}",
        "SUMMARY:Holiday", "END:VEVENT",
        "BEGIN:VEVENT", "UID:d", f"DTSTART;TZID={TZ}:{old:%Y%m%d}T180000", f"DTEND;TZID={TZ}:{old:%Y%m%d}T190000",
        "SUMMARY:Old one-off", "END:VEVENT",
        "END:VCALENDAR", ""])
    p = tmp / "cal.ics"
    p.write_text(text, "utf-8")
    return p.as_uri()


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="sabha-personal-"))

    # 1. calendar parsing, no hub
    url = ics_file(tmp)
    week = agenda.upcoming(url, TZ, days=7)
    titles = [r["title"] for r in week]
    weekdays = sum(1 for d in range(7) if (dt.datetime.now(ZoneInfo(TZ)).date() + dt.timedelta(days=d)).weekday() < 5)
    check("agenda: weekly lecture expanded on each weekday of the week", titles.count("VLSI lecture") == weekdays, titles)
    check("agenda: today's one-off with escaped comma", "Lab review, with Prof" in titles, titles)
    check("agenda: all-day holiday tomorrow", any(r["title"] == "Holiday" and r["all_day"] for r in week), week)
    check("agenda: an old one-off is not shown", "Old one-off" not in titles, titles)
    lab = next((r for r in week if r["title"].startswith("Lab")), {})
    check("agenda: times are the owner's local time", lab.get("start", "").endswith("10:00+05:30"), lab)
    inv = agenda.invite("Sync", dt.datetime(2026, 12, 8, 15, 0, tzinfo=ZoneInfo(TZ)), dt.datetime(2026, 12, 8, 16, 0, tzinfo=ZoneInfo(TZ)),
                        "me@example.com", ["me@example.com", "a@example.com"], "Room 1", "notes; with, commas")
    check("invite: METHOD:REQUEST in UTC with attendees", "METHOD:REQUEST" in inv and "DTSTART:20261208T093000Z" in inv
          and inv.count("ATTENDEE") == 2 and "notes\\; with\\, commas" in inv, inv)

    # 4. phone helpers, no hub
    tw = phone.twiml_turn("Hi & welcome", "https://x.test/hook/audio/abc.wav", "https://x.test/hook/twilio/c1/turn")
    check("twiml: a turn plays the agent's audio inside a speech Gather", '<Gather input="speech"' in tw and "<Play>https://x.test/hook/audio/abc.wav</Play>" in tw, tw)
    check("twiml: no audio falls back to Say, escaped", "Hi &amp; welcome" in phone.twiml_message("Hi & welcome"))
    params = {"CallSid": "CA1", "SpeechResult": "yes please"}
    import base64, hashlib, hmac
    sig = base64.b64encode(hmac.new(b"tok", ("https://x.test/hook/twilio/c1/turn" + "CallSidCA1SpeechResultyes please").encode(), hashlib.sha1).digest()).decode()
    check("twilio signature: a right one passes", phone.valid_signature("tok", "https://x.test/hook/twilio/c1/turn", params, sig))
    check("twilio signature: a wrong one fails", not phone.valid_signature("tok", "https://x.test/hook/twilio/c1/turn", {**params, "SpeechResult": "no"}, sig))

    # the hub
    port = 8796
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, PYTHONPATH=str(ROOT), SABHA_MOCK_SPEED="40")
    for k in ("SABHA_DRIVE", "SABHA_HUB", "SABHA_AGENT_TOKEN", "CALENDAR_ICS_URL", "OWNER_EMAIL", "OWNER_PHONE"):
        env.pop(k, None)
    proc = subprocess.Popen([sys.executable, "-m", "sabha", "--demo", "--token", TOKEN, "--port", str(port), "--data", str(tmp / "data")],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=open(tmp / "hub.log", "w"))

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + TOKEN})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}
        except (urllib.error.URLError, ConnectionError):
            return 0, {}

    def tool(tool_name, **args):
        return call("POST", "/api/personal/tool", {"name": tool_name, "args": args})[1].get("text", "")

    try:
        check("hub up", wait(lambda: call("GET", "/api/state")[0] == 200, 60) is not None)
        # 2. connectors and settings
        st, p = call("GET", "/api/personal")
        check("personal: ten tools", st == 200 and len(p.get("tools") or []) == 10, p.get("tools"))
        check("connectors: nothing set up yet, each says how", not any(c["ok"] for c in p["connectors"].values())
              and all(c["how"] for c in p["connectors"].values()), p.get("connectors"))
        out = tool("check_email")
        check("a tool that is not set up says how to set it up", "not set up" in out and "SMTP_PASSWORD" in out, out)
        st, p = call("PUT", "/api/personal", {"owner": {"name": "Test Owner", "email": "owner@example.com", "phone": "+91 98765 43210", "tz": TZ},
                                              "calendar": {"ics_url": url}})
        check("settings saved; the calendar address does not come back", st == 200 and p["settings"]["calendar"]["ics_url"] == "(set)"
              and p["owner"]["name"] == "Test Owner" and p["connectors"]["calendar"]["ok"], p.get("settings"))
        out = tool("agenda", days=1)
        check("agenda tool through the hub", "Lab review, with Prof" in out and "SJT 501" in out, out)
        # fake SMTP and Twilio: hosts that refuse, so nothing is ever sent
        call("PUT", "/api/notify", {"email": {"host": "127.0.0.1", "port": "1", "user": "owner@example.com", "password": "x", "to": "owner@example.com"},
                                     "call": {"provider": "twilio", "twilio_sid": "ACtest", "twilio_token": "tok", "twilio_from": "+10000000000"}})
        st, p = call("GET", "/api/personal")
        check("email and phone show as set up", p["connectors"]["email"]["ok"] and p["connectors"]["phone"]["ok"], p.get("connectors"))

        # 3. approvals
        out = tool("save_contact", name="Riya Sharma", email="riya@example.com", phone="+91 90000 00001")
        check("save_contact", out.startswith("Saved"), out)
        out = tool("send_email", to=["Riya"], subject="Notes", body="Here are the notes.")
        check("email to someone else waits for approval (contact name resolved)", "Waiting for the owner's approval" in out, out)
        st, p = call("GET", "/api/personal")
        a1 = next((a for a in p["approvals"] if a["tool"] == "send_email"), {})
        check("the approval names the real address", "riya@example.com" in a1.get("summary", ""), a1)
        out = tool("call_phone", to="Riya", converse=True, purpose="confirm Tuesday's meeting")
        check("a call to someone else waits for approval", "Waiting for the owner's approval" in out, out)
        out = tool("add_event", title="Project sync", start="2026-12-09 15:00", invite=["riya@example.com"])
        check("an invitation to someone else waits for approval", "Waiting for the owner's approval" in out, out)
        out = tool("send_email", to=["nobody"], subject="x", body="y")
        check("an unknown name is not turned into an address", "no email address for nobody" in out, out)
        st, d = call("POST", f"/api/personal/approvals/{a1['id']}", {"decision": "deny"})
        check("deny", st == 200 and d["status"] == "denied", d)
        a3 = next(a for a in call("GET", "/api/personal")[1]["approvals"] if a["tool"] == "add_event")
        st, d = call("POST", f"/api/personal/approvals/{a3['id']}", {"decision": "approve"})
        check("approve runs it (here the refused SMTP makes it 'failed', with the reason)", st == 200 and d["status"] == "failed" and d["result"], d)
        out = tool("send_email", to=["owner@example.com"], subject="To me", body="hi")
        check("email to the owner does not wait (it runs, and fails on the refused SMTP)", "Waiting" not in out and "failed" in out, out)
        out = tool("approvals")
        check("approvals tool lists them", "denied" in out and "failed" in out and "pending" in out, out)
        audit = (tmp / "data" / "personal" / "audit.jsonl").read_text("utf-8")
        check("audit log has the asks and decisions", "approval_asked" in audit and "approval_denied" in audit and "approval_approved" in audit)

        # 5. personal chat
        st, r = call("POST", "/api/personal/chat", {"text": "What is on my calendar today?"})
        check("personal chat replies", st == 200 and len(r.get("reply") or "") > 5, r)
        st, s = call("GET", "/api/state")
        th = [t for t in s.get("threads") or [] if t.get("title") == "Personal"]
        check("a Personal Talk thread holds the conversation", len(th) == 1, [t.get("title") for t in s.get("threads") or []])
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
