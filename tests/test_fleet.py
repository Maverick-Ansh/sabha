"""End-to-end and unit tests for AGY-01 fleet optimizations, scoped join tokens, unified router,
worker/coordinator modes, remote orchestration proxies, and security/reliability fixes.

Run: python tests/test_fleet.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from aiohttp import ClientSession, web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["SABHA_BOX_POLL_S"] = "2"
os.environ["SABHA_BOXES_LOCAL"] = "1"

from sabha import desktools  # noqa: E402
from sabha.provision import agent_token  # noqa: E402
from sabha.research import llm as rllm  # noqa: E402
from sabha.research import sources as rsrc  # noqa: E402
from sabha.server import Config, Hub, create_app  # noqa: E402


async def start_site(app: web.Application) -> tuple[web.AppRunner, int]:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port


async def start_fake_openai(tag: str, *, fail: list[bool], stream_only: bool = False, delay: float = 0.0):
    calls: list[dict] = []

    async def models(request):
        if fail[0]:
            return web.json_response({"error": "down"}, status=503)
        return web.json_response({"object": "list", "data": [{"id": "deep"}, {"id": "reader"}]})

    async def chat(request):
        if fail[0]:
            return web.json_response({"error": f"{tag} down"}, status=503)
        body = await request.json()
        calls.append(body)
        if delay:
            await asyncio.sleep(delay)
        if body.get("stream") or stream_only:
            resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            ev1 = {"id": f"cmpl-{tag}", "choices": [{"delta": {"content": f"hello from {tag}"}, "finish_reason": None}]}
            ev2 = {"id": f"cmpl-{tag}", "choices": [{"delta": {}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}}
            await resp.write(f"data: {json.dumps(ev1)}\n\n".encode())
            await resp.write(f"data: {json.dumps(ev2)}\n\n".encode())
            await resp.write(b"data: [DONE]\n\n")
            await resp.write_eof()
            return resp
        return web.json_response({
            "id": f"cmpl-{tag}",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": f"hello from {tag}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        })

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/chat/completions", chat)
    runner, port = await start_site(app)
    return runner, port, calls


def test_unit_fixes() -> None:
    # 1. Dynamic 2027+ arXiv year guard in sources._refs_from
    refs = rsrc._refs_from("See 2701.12345 and 2612.54321 and 2401.00001 and 9901.00001", "2401.00001")
    assert "2701.12345" in refs, f"2027 arXiv id dropped: {refs}"
    assert "2612.54321" in refs, refs
    assert "2401.00001" not in refs, refs
    assert "9901.00001" not in refs, refs

    # 2. Read-only SQL guard in desktools.run_sql
    for bad in ("DROP TABLE foo", "COPY (SELECT 1) TO '/tmp/x'", "ATTACH '/tmp/a.db'", "CREATE TABLE x(a INT)"):
        r = desktools.run_sql(bad)
        assert "error" in r and "read-only" in r["error"], f"write SQL was not blocked: {bad} -> {r}"

    # 3. research/llm.py _by_key prevents alias collision on same URL
    rllm._by_key.clear()
    ep1 = rllm._by_key[("deep", "http://x/api/relay/8001/v1")] = rllm.Endpoint("deep", "http://x/api/relay/8001/v1", "deep", 4, 16384)
    ep2 = rllm._by_key[("reader", "http://x/api/relay/8001/v1")] = rllm.Endpoint("reader", "http://x/api/relay/8001/v1", "reader", 10, 16384)
    assert ep1 is not ep2 and ep1.role == "deep" and ep2.role == "reader" and ep2.conc == 10
    print("[ok] unit fixes (2027 arXiv, read-only SQL, llm.py alias key)")


async def test_fleet_e2e() -> None:
    with tempfile.TemporaryDirectory(prefix="sabha_fleet_") as tmp:
        tmp_p = Path(tmp)
        fail_a, fail_b = [False], [False]
        r_a, port_a, calls_a = await start_fake_openai("boxA", fail=fail_a, delay=0.05)
        r_b, port_b, calls_b = await start_fake_openai("boxB", fail=fail_b, stream_only=True, delay=0.05)

        # Start Headless Coordinator (no local GPUs, master token = "coord-master-secret")
        coord_cfg = Config(host="127.0.0.1", port=0, data_dir=tmp_p / "coord", token="coord-master-secret", coordinator=True)
        coord_hub = Hub(coord_cfg)
        coord_app = create_app(coord_hub)
        r_coord, port_coord = await start_site(coord_app)
        coord_hub.cfg.port = port_coord
        coord_hub.public_link = f"http://127.0.0.1:{port_coord}/#token={coord_cfg.token}"

        # Start Slim Worker Box (different random token = "worker-own-token")
        worker_cfg = Config(host="127.0.0.1", port=0, data_dir=tmp_p / "worker", token="worker-own-token", worker=True)
        worker_hub = Hub(worker_cfg)
        worker_app = create_app(worker_hub)
        r_worker, port_worker = await start_site(worker_app)
        worker_hub.cfg.port = port_worker
        worker_hub.public_link = f"http://127.0.0.1:{port_worker}/#token={worker_cfg.token}"

        try:
            async with ClientSession() as http:
                coord_hdr = {"Authorization": f"Bearer {coord_cfg.token}"}

                # 1. Scoped invite never leaks master token
                async with http.get(f"http://127.0.0.1:{port_coord}/api/boxes/invite?origin=http://127.0.0.1:{port_coord}",
                                    headers=coord_hdr) as resp:
                    assert resp.status == 200
                    inv = await resp.json()
                jt = inv["join_token"]
                assert jt.startswith("sjw_"), inv
                assert coord_cfg.token not in inv["one_liner"] and coord_cfg.token not in inv["cell"], "MASTER TOKEN LEAKED!"
                assert f"#join={jt}" in inv["one_liner"] and "scripts/join.py" in inv["one_liner"]

                # 2. Scoped join token MUST be rejected on admin routes (401)
                join_hdr = {"Authorization": f"Bearer {jt}"}
                for path in ("/api/state", "/api/settings", "/api/boxes", "/api/fleet/status"):
                    async with http.get(f"http://127.0.0.1:{port_coord}{path}", headers=join_hdr) as resp:
                        assert resp.status == 401, f"join_token should not access {path}: got {resp.status}"

                # Register a local model on worker_hub (pointing at fake OpenAI B on a valid relay port? No, relay checks 8000-8009,
                # so register fake OpenAI B directly on coord as a remote-style endpoint + test worker announce!)
                # First test worker announcing via scoped join_token!
                async with http.post(f"http://127.0.0.1:{port_coord}/api/boxes/announce",
                                     headers=join_hdr,
                                     json={"link": worker_hub.public_link, "label": "Teammate-Kaggle"}) as resp:
                    assert resp.status == 200, await resp.text()
                    linked = await resp.json()
                assert linked["label"] == "Teammate-Kaggle", linked
                bid = linked["id"]

                # 3. Verify _tell sent scoped join link (not master token) to worker_hub
                await asyncio.sleep(0.2)
                assert worker_hub.boxes.upstream.get("token") != coord_cfg.token, "hub leaked master token to worker!"
                assert worker_hub.boxes.upstream.get("token") == jt

                # 4. Rotate join token: old join token must now return 401 on announce!
                async with http.post(f"http://127.0.0.1:{port_coord}/api/boxes/invite/rotate", headers=coord_hdr) as resp:
                    assert resp.status == 200
                    inv2 = await resp.json()
                assert inv2["join_token"] != jt
                async with http.post(f"http://127.0.0.1:{port_coord}/api/boxes/announce",
                                     headers=join_hdr, json={"link": worker_hub.public_link}) as resp:
                    assert resp.status == 401, "rotated join token still accepted!"

                # 5. Remote proxy route reaches worker safely
                async with http.get(f"http://127.0.0.1:{port_coord}/api/boxes/{bid}/models/deep/log", headers=coord_hdr) as resp:
                    assert resp.status in (200, 404), f"unexpected proxy status: {resp.status}"

                # 6. Unified Fleet Router: register Box A (conc=1) and Box B (conc=2) as 'deep' on coordinator
                m_a = coord_hub.models.create({"name": "Deep A", "kind": "chat", "base_url": f"http://127.0.0.1:{port_a}/v1",
                                               "served_name": "deep", "concurrency": 1})
                m_b = coord_hub.models.create({"name": "Deep B", "kind": "chat", "base_url": f"http://127.0.0.1:{port_b}/v1",
                                               "served_name": "deep", "concurrency": 2})
                await coord_hub.models.probe(m_a["id"])
                await coord_hub.models.probe(m_b["id"])
                assert m_a["status"] == "ready" and m_b["status"] == "ready"

                # Fleet status reports both servers
                async with http.get(f"http://127.0.0.1:{port_coord}/api/fleet/status", headers=coord_hdr) as resp:
                    assert resp.status == 200
                    fst = await resp.json()
                assert fst["roles"]["deep"]["ready"] == 2 and fst["roles"]["deep"]["conc"] == 3, fst

                # Agent token can call /api/fleet/v1/chat/completions (dsh needs zero master/box tokens!)
                ag_hdr = {"Authorization": f"Bearer {agent_token(coord_cfg.token)}"}
                async with http.get(f"http://127.0.0.1:{port_coord}/api/fleet/v1/models", headers=ag_hdr) as resp:
                    assert resp.status == 200
                    ml = await resp.json()
                assert any(x["id"] == "deep" for x in ml["data"]), ml

                # Fire 3 concurrent calls -> must spread across BOTH boxA (conc=1) and boxB (conc=2)!
                async def call_fleet(i: int):
                    async with http.post(f"http://127.0.0.1:{port_coord}/api/fleet/v1/chat/completions",
                                         headers=ag_hdr,
                                         json={"model": "deep", "messages": [{"role": "user", "content": f"hi {i}"}]}) as r:
                        assert r.status == 200, await r.text()
                        return await r.json()

                res = await asyncio.gather(call_fleet(1), call_fleet(2), call_fleet(3))
                assert len(res) == 3
                assert len(calls_a) >= 1 and len(calls_b) >= 1, f"did not load-balance: A={len(calls_a)}, B={len(calls_b)}"
                print(f"[ok] fleet load balancing (A={len(calls_a)}, B={len(calls_b)})")

                # 7. Automatic mid-flight failover: kill Box B (highest conc), next call MUST fail over to Box A!
                fail_b[0] = True
                before_a = len(calls_a)
                r_failover = await call_fleet(4)
                assert "boxA" in r_failover["choices"][0]["message"]["content"], r_failover
                assert len(calls_a) == before_a + 1
                print("[ok] fleet automatic mid-flight failover (boxB down -> transparently served by boxA)")

                # 8. Streaming SSE through fleet router works
                async with http.post(f"http://127.0.0.1:{port_coord}/api/fleet/v1/chat/completions",
                                     headers=ag_hdr,
                                     json={"model": "deep", "stream": True, "messages": [{"role": "user", "content": "stream"}]}) as r:
                    assert r.status == 200
                    body = await r.text()
                assert "hello from boxA" in body and "[DONE]" in body
                print("[ok] fleet streaming SSE")

                # 9. Specialists recover / delete / export
                sp_dir = coord_hub.specialists.home / "sp_test1"
                sp_dir.mkdir(parents=True, exist_ok=True)
                (sp_dir / "job.json").write_text(json.dumps({"id": "sp_test1", "title": "t", "status": "queued", "steps": []}), "utf-8")
                (sp_dir / "outputs.jsonl").write_text('{"id":"1","answer":"ok"}\n', "utf-8")
                coord_hub.specialists.recover()
                assert json.loads((sp_dir / "job.json").read_text("utf-8"))["status"] == "failed"
                async with http.get(f"http://127.0.0.1:{port_coord}/api/specialists/sp_test1/export?token={coord_cfg.token}") as r:
                    assert r.status == 200
                    assert '"answer":"ok"' in await r.text()
                async with http.delete(f"http://127.0.0.1:{port_coord}/api/specialists/sp_test1", headers=coord_hdr) as r:
                    assert r.status == 200
                assert not sp_dir.exists()
                print("[ok] specialists recover / export / delete")

        finally:
            await r_worker.cleanup()
            await r_coord.cleanup()
            await r_a.cleanup()
            await r_b.cleanup()


def main() -> int:
    test_unit_fixes()
    asyncio.run(test_fleet_e2e())
    print("ALL FLEET TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
