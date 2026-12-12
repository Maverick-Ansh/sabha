"""Tests for Nirmana v2:
1. Seamless 1-Big-Model (27B TP=2) swap over Dual 9B
2. Smart multi-small packing (auto-rebalancing VRAM on one GPU, 4+ small models across 2x T4)
3. Saved task-specific model combinations (CRUD + atomic apply)
4. MakeYourWorkFlow visual multi-agent engine (parallel fan-out, typed comms, feedback loops, human feedback re-loop)
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sabha.server import Config, Hub, create_app


async def test_models_packing_swap_and_combos() -> None:
    with tempfile.TemporaryDirectory() as td:
        hub = Hub(Config(data_dir=Path(td), demo=True, no_auth=True))
        app = create_app(hub)
        async with TestClient(TestServer(app)) as cli:
            # 1. Start by applying Dual 9B built-in preset
            r = await cli.get("/api/nirmana/combos")
            assert r.status == 200
            combos = await r.json()
            ids = [p["id"] for p in combos["builtin"]]
            assert "dual-9b-default" in ids and "strong-27b" in ids, ids
            assert any("swarm" in pid for pid in ids), ids

            r = await cli.post("/api/nirmana/combos/apply", json={"builtin_id": "dual-9b-default"})
            assert r.status == 200, await r.text()
            lay = (await r.json())["servers"]
            assert len(lay) == 2 and lay[0]["hf"] == "cyankiwi/Qwen3.5-9B-AWQ-4bit"

            # 2. Plan 1 Big 27B (TP=2) across [0, 1] while Dual 9B is loaded -> must offer seamless replace!
            r = await cli.post("/api/nirmana/plan", json={"hf": "cyankiwi/Qwen3.5-27B-AWQ-4bit", "gpus": [0, 1], "ctx": 32768})
            assert r.status == 200, await r.text()
            p = await r.json()
            assert p["fits"] == "no", p
            assert p["fits_replace"] in ("yes", "tight"), p
            assert len(p["replace_roles"]) == 2, p
            assert p["replace_ctx_fit"] >= 16384, p

            # Seamless 1-click swap into 27B TP=2
            r = await cli.post("/api/nirmana/load", json={"hf": "cyankiwi/Qwen3.5-27B-AWQ-4bit", "gpus": [0, 1], "ctx": 32768, "replace_gpu": True})
            assert r.status == 200, await r.text()
            res = await r.json()
            assert res["role"] == "deep" and res["server"]["tp"] == 2 and res["server"]["gpus"] == [0, 1]
            print("PASS  Seamless 27B (TP=2) swap over Dual 9B")

            # 3. Smart Multi-Small Packing: replace GPU 0 with 2B, then pack a 2nd 2B onto GPU 0!
            r = await cli.post("/api/nirmana/load", json={"hf": "Qwen/Qwen3.5-2B", "gpus": [0], "ctx": 16384, "replace_gpu": True})
            assert r.status == 200, await r.text()

            r = await cli.post("/api/nirmana/plan", json={"hf": "Qwen/Qwen3.5-2B", "gpus": [0], "ctx": 16384})
            assert r.status == 200, await r.text()
            p2 = await r.json()
            assert p2["fits"] in ("yes", "tight"), f"2nd 2B should auto-pack onto GPU 0: {p2}"
            assert len(p2["rebalance"]) == 1, p2

            r = await cli.post("/api/nirmana/load", json={"hf": "Qwen/Qwen3.5-2B", "gpus": [0], "ctx": 16384})
            assert r.status == 200, await r.text()
            res2 = await r.json()
            assert len(res2["rebalanced"]) == 1, res2

            # Also pack two 0.8B models onto GPU 1 -> 4 models total across 2 GPUs!
            r = await cli.post("/api/nirmana/load", json={"hf": "Qwen/Qwen3.5-0.8B", "gpus": [1], "ctx": 16384})
            assert r.status == 200, await r.text()
            r = await cli.post("/api/nirmana/load", json={"hf": "Qwen/Qwen3.5-0.8B", "gpus": [1], "ctx": 16384})
            assert r.status == 200, await r.text()

            fg = await (await cli.get("/api/nirmana/forge")).json()
            assert len(fg["servers"]) == 4, fg["servers"]
            ports = {s["port"] for s in fg["servers"]}
            assert len(ports) == 4, ports
            print("PASS  Smart multi-small packing (4 models packed across 2x T4 with auto-rebalance)")

            # 4. Save this 4-model stack as a Task-Specific Model Combination, switch to 27B, then restore!
            r = await cli.post("/api/nirmana/combos", json={"name": "Fast 4x Agent Swarm", "task": "Multi-Agent Play", "note": "2x 2B + 2x 0.8B"})
            assert r.status == 201, await r.text()
            cb = (await r.json())["combo"]
            assert cb["name"] == "Fast 4x Agent Swarm" and len(cb["servers"]) == 4

            r = await cli.post("/api/nirmana/combos/apply", json={"builtin_id": "strong-27b"})
            assert r.status == 200
            fg2 = await (await cli.get("/api/nirmana/forge")).json()
            assert len(fg2["servers"]) == 1 and "27B" in fg2["servers"][0]["hf"]

            r = await cli.post("/api/nirmana/combos/apply", json={"combo_id": cb["id"]})
            assert r.status == 200
            fg3 = await (await cli.get("/api/nirmana/forge")).json()
            assert len(fg3["servers"]) == 4

            r = await cli.delete(f"/api/nirmana/combos/{cb['id']}")
            assert r.status == 200
            print("PASS  Task-specific model combinations CRUD + atomic switch")


async def test_makeyourworkflow_engine() -> None:
    with tempfile.TemporaryDirectory() as td:
        hub = Hub(Config(data_dir=Path(td), demo=True, no_auth=True))
        app = create_app(hub)
        async with TestClient(TestServer(app)) as cli:
            r = await cli.get("/api/nirmana/workflows")
            assert r.status == 200
            d = await r.json()
            assert len(d["templates"]) >= 3 and len(d["comms"]) == 6

            # Save a custom play based on Writer <-> Critic Loop
            tpl = d["templates"][0]
            r = await cli.post("/api/nirmana/workflows", json={**tpl, "name": "My Launch Play"})
            assert r.status == 201, await r.text()
            wf = await r.json()
            assert wf["id"].startswith("wf_")

            # Play it -> should run Round 1 (Drafter -> Critic) then loop to Round 2 (Drafter -> Critic APPROVED)
            r = await cli.post("/api/nirmana/workflows/runs", json={"workflow_id": wf["id"], "input": "Design a fast KV cache eviction policy"})
            assert r.status == 201, await r.text()
            rid = (await r.json())["id"]

            run = {}
            for _ in range(60):
                await asyncio.sleep(0.1)
                run = await (await cli.get(f"/api/nirmana/workflows/runs/{rid}")).json()
                if run["status"] in ("done", "failed", "stopped"):
                    break
            assert run["status"] == "done", run
            assert run["rounds"] == 2, f"Expected 2-round feedback loop, got {run['rounds']}"
            assert len(run["transcript"]) == 4, f"Expected 4 turns (2 rounds x 2 agents), got {len(run['transcript'])}"
            assert run["transcript"][-1]["approved"] is True
            print("PASS  MakeYourWorkFlow 2-agent live feedback loop + auto-approve")

            # Send playful human feedback + trigger live revision loop!
            r = await cli.post(f"/api/nirmana/workflows/runs/{rid}/feedback",
                               json={"rating": "up", "note": "Make it even punchier with Python pseudocode", "rerun": True})
            assert r.status == 200, await r.text()
            fb = await r.json()
            assert fb["rerun"] and fb["rerun"]["id"] != rid
            rid2 = fb["rerun"]["id"]
            run2 = {}
            for _ in range(60):
                await asyncio.sleep(0.1)
                run2 = await (await cli.get(f"/api/nirmana/workflows/runs/{rid2}")).json()
                if run2["status"] in ("done", "failed", "stopped"):
                    break
            assert run2["status"] == "done" and "pseudocode" in run2["human_feedback"]
            print("PASS  MakeYourWorkFlow live human feedback re-loop")

            # Parallel Council -> Judge template
            tpl2 = d["templates"][1]
            r = await cli.post("/api/nirmana/workflows/runs", json={"workflow": tpl2, "input": "2x 9B vs 1x 27B on Kaggle T4x2"})
            assert r.status == 201, await r.text()
            rid3 = (await r.json())["id"]
            run3 = {}
            for _ in range(60):
                await asyncio.sleep(0.1)
                run3 = await (await cli.get(f"/api/nirmana/workflows/runs/{rid3}")).json()
                if run3["status"] in ("done", "failed", "stopped"):
                    break
            assert run3["status"] == "done" and len(run3["transcript"]) == 3
            assert run3["transcript"][-1]["role"] == "Judge"
            print("PASS  MakeYourWorkFlow parallel fan-out -> Judge fan-in")

            r = await cli.delete(f"/api/nirmana/workflows/{wf['id']}")
            assert r.status == 200

            # Fan Favourites: list, publish custom agent & play, recruit into live crew, and run favorite play!
            favs = await (await cli.get("/api/nirmana/favorites")).json()
            assert len(favs["plays"]) >= 6 and len(favs["agents"]) >= 6, favs

            # Recruit curated agent Vikram into live Crew & Talk
            rec = await (await cli.post("/api/nirmana/favorites/recruit", json={"id": "fav_ag_vikram"})).json()
            assert rec["agent"]["name"] == "Vikram" and rec["agent"]["avatar"] == "crown" and rec["already"] is False
            rec2 = await (await cli.post("/api/nirmana/favorites/recruit", json={"id": "fav_ag_vikram"})).json()
            assert rec2["already"] is True

            # Publish a user-saved agent config + play to Fan Favourites
            sa = await (await cli.post("/api/nirmana/favorites", json={
                "kind": "agent", "name": "Chanakya", "role": "Grand Strategist", "hue": "sun", "avatar": "shield", "model_role": "deep",
            })).json()
            assert sa["item"]["name"] == "Chanakya"

            # Run a curated Fan Favourite play by its id
            r = await cli.post("/api/nirmana/workflows/runs", json={"workflow_id": "fav_play_code_court", "input": "Tiny Python ring buffer"})
            assert r.status == 201, await r.text()
            fid_run = (await r.json())["id"]
            fr = {}
            for _ in range(60):
                await asyncio.sleep(0.1)
                fr = await (await cli.get(f"/api/nirmana/workflows/runs/{fid_run}")).json()
                if fr["status"] != "running":
                    break
            assert fr["status"] == "done" and fr["rounds"] == 2
            assert await (await cli.delete(f"/api/nirmana/favorites/{sa['item']['id']}")).json() == {"ok": True, "id": sa["item"]["id"]}
            print("PASS  Fan Favourites (curated plays + royal agent configs + 1-click recruit + save/delete)")


def main() -> None:
    asyncio.run(test_models_packing_swap_and_combos())
    asyncio.run(test_makeyourworkflow_engine())
    print("ALL NIRMANA V2 TESTS PASSED")


if __name__ == "__main__":
    main()
