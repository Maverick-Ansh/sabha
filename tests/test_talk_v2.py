"""Tests for Talk v2:
1. Custom agent creation with cute royal avatar persistence
2. Multi-agent Talk in one thread (both agents reply in turn & persist to state.json)
3. Nirmana MakeYourWorkFlow executed directly inside a Talk thread & persisted
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["SABHA_MOCK_SPEED"] = "8"

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sabha.server import Config, Hub, create_app


async def test_talk_v2() -> None:
    with tempfile.TemporaryDirectory() as td:
        hub = Hub(Config(data_dir=Path(td), demo=True, no_auth=True))
        app = create_app(hub)
        async with TestClient(TestServer(app)) as cli:
            st = await (await cli.get("/api/state")).json()
            model_id = st["models"][0]["id"]

            # 1. Create custom agent with royal avatar
            r = await cli.post("/api/agents", json={
                "name": "Arya", "role": "royal architect", "hue": "lilac", "avatar": "crown", "model_id": model_id,
            })
            assert r.status == 200, await r.text()
            a1 = await r.json()
            assert a1["avatar"] == "crown"

            r = await cli.post("/api/agents", json={
                "name": "Kavi", "role": "sharp critic", "hue": "sky", "avatar": "owl", "model_id": model_id,
            })
            assert r.status == 200, await r.text()
            a2 = await r.json()
            assert a2["avatar"] == "owl"

            # 2. Multi-agent Talk in one thread
            t = await (await cli.post("/api/threads", json={"agent_id": a1["id"]})).json()
            tid = t["id"]
            r = await cli.post(f"/api/threads/{tid}/messages", json={
                "content": "Should we ship Dual 9B today?",
                "agent_ids": [a1["id"], a2["id"]],
            })
            assert r.status == 200, await r.text()

            full = {}
            for _ in range(60):
                await asyncio.sleep(0.1)
                full = await (await cli.get(f"/api/threads/{tid}")).json()
                if not full.get("busy"):
                    break
            assert not full["busy"]
            asst = [m for m in full["messages"] if m["role"] == "assistant"]
            assert len(asst) == 2, asst
            assert asst[0]["agent_name"] == "Arya" and asst[0]["agent_avatar"] == "crown"
            assert asst[1]["agent_name"] == "Kavi" and asst[1]["agent_avatar"] == "owl"
            print("PASS  Multi-agent Talk + royal avatars")

            # 3. Run a Nirmana workflow directly inside Talk!
            wfs = await (await cli.get("/api/nirmana/workflows")).json()
            wf_id = wfs["templates"][0]["id"]  # writer-critic-play
            r = await cli.post(f"/api/threads/{tid}/messages", json={
                "content": "Give a punchy 1-line tagline for Sabha.",
                "workflow_id": wf_id,
            })
            assert r.status == 200, await r.text()

            for _ in range(80):
                await asyncio.sleep(0.1)
                full = await (await cli.get(f"/api/threads/{tid}")).json()
                if not full.get("busy"):
                    break
            assert not full["busy"]
            wf_msgs = [m for m in full["messages"] if (m.get("meta") or {}).get("workflow")]
            assert len(wf_msgs) >= 2, wf_msgs
            print("PASS  Nirmana workflow reflected & executed inside Talk")

            # 4. Verify thread persistence to state.json
            hub.store.save_now()
            saved = json.loads((Path(td) / "state.json").read_text("utf-8"))
            saved_t = next((x for x in saved["threads"] if x["id"] == tid), None)
            assert saved_t is not None and len(saved_t["messages"]) == len(full["messages"])
            print("PASS  Talk threads & multi-agent/workflow messages persist to state.json")


if __name__ == "__main__":
    asyncio.run(test_talk_v2())
    print("ALL TALK V2 TESTS PASSED")
