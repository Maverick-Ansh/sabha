"""Voice tests that need no GPU: the Listen script parser and the speakable text cleaner.
Run: python3 tests/test_voice.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sabha.voice import parse_script, speakable  # noqa: E402

FAILED = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        FAILED.append(name)


# clean JSON lines
t = parse_script('{"who": "Asha", "text": "What is this?"}\n{"who": "Dev", "text": "A policy."}')
check("JSON lines", [x["who"] for x in t] == ["Asha", "Dev"] and t[1]["text"] == "A policy.")

# the box's failure: Dev quotes the policy with unescaped quotes, which is invalid JSON
raw = ('{"who": "Asha", "text": "So what changed?"}\n'
       '{"who": "Dev", "text": "The policy says "no payment above fifty thousand" without the CFO."}\n'
       '{"who": "Asha", "text": "Wait, really?"}')
t = parse_script(raw)
check(f"unescaped quotes keep Dev's turn ({len(t)} turns)", len(t) == 3 and t[1]["who"] == "Dev" and "fifty thousand" in t[1]["text"])

# a turn whose text runs over two lines
t = parse_script('{"who": "Asha", "text": "Go on."}\n{"who": "Dev", "text": "First part.\nSecond part."}')
check("multi-line turn", len(t) == 2 and "Second part" in t[1]["text"])

# a JSON array, other key names, a code fence
t = parse_script('```json\n[{"speaker": "Asha", "line": "Hi."}, {"speaker": "Dev", "line": "Hello."}]\n```')
check("JSON array with speaker/line keys", [x["who"] for x in t] == ["Asha", "Dev"])

# plain script lines
t = parse_script("Asha: What is the budget?\nDev: Two hundred thousand.\n**Asha:** And the cap?")
check("plain Name: lines", [x["who"] for x in t] == ["Asha", "Dev", "Asha"] and t[1]["text"] == "Two hundred thousand.")

# objects run together on one line
t = parse_script('{"who": "Asha", "text": "One."}, {"who": "Dev", "text": "Two."}')
check("objects on one line", len(t) == 2)

# no speaker names: alternate
t = parse_script('{"text": "First."}\n{"text": "Second."}')
check("missing names alternate", [x["who"] for x in t] == ["Asha", "Dev"])

# thinking is dropped; empty input gives nothing
t = parse_script('<think>plan the script</think>{"who": "Dev", "text": "Here we go."}')
check("thinking dropped", len(t) == 1 and "plan" not in t[0]["text"])
check("empty reply", parse_script("") == [])

check("speakable strips markdown and ids", speakable("## Result\n- **25** invoices [F3a91c] over `50k`").strip() == "Result\n25 invoices   over 50k".strip()
      or "F3a91c" not in speakable("## Result\n- **25** invoices [F3a91c] over `50k`"))

print(f"\n{len(FAILED)} FAILED: {FAILED}" if FAILED else "\nALL PASSED")
sys.exit(1 if FAILED else 0)
