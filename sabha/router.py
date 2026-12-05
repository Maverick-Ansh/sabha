"""Unified hub-level OpenAI-compatible fleet LLM router.

Every Sabha mode — Talk, Council, Work (dsh), Desk, Nirmana Flows, Specialists, Provision, and
external OpenAI-SDK clients — can target `http://127.0.0.1:<port>/api/fleet/v1` (or the hub's
public link + `/api/fleet/v1`) with `model="deep" | "reader" | "s1" | "auto" | <model_id>`.

What this gives the whole app (previously only research/llm.py had pooling):
  1. Multi-box load balancing across local GPUs and every linked Kaggle/Colab teammate box:
     biggest server first, then least loaded, then local over remote on ties.
  2. Automatic failover: connection errors, timeouts, or 401/403/404/429/5xx before the first
     byte bench the failing box for 60 s and immediately retry on the next healthy box.
  3. Cloudflare 100 s timeout protection: remote calls always stream SSE upstream, even when the
     caller asked for `stream: false` (reassembled into standard OpenAI JSON transparently).
  4. Secret isolation: `dsh` agents only need `SABHA_AGENT_TOKEN` to reach `/api/fleet/v1` —
     they never see any teammate's `SABHA_BOX_KEY_*` or the owner's master `SABHA_TOKEN`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp
from aiohttp import web

from .models import auth_headers
from .research_run import read_boot
from .util import ApiError

log = logging.getLogger("sabha.router")

ROLE_FALLBACKS = {
    "s1": ["reader", "deep"],
    "reader": ["deep"],
    "deep": ["reader"],
    "auto": ["deep", "reader"],
}
DEFAULT_CONC = {"deep": 4, "reader": 6, "s1": 16}
BENCH_S = 60.0
FAILOVER_STATUS = {401, 403, 404, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 530}


def _is_remote(base_url: str) -> bool:
    u = (base_url or "").strip().lower()
    return not u.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))


def _conc_of(model: dict) -> int:
    c = int(model.get("concurrency") or 0)
    if c > 0:
        return c
    role = (model.get("served_name") or "").lower()
    return DEFAULT_CONC.get(role, 4)


class FleetRouter:
    def __init__(self, hub):
        self.hub = hub
        self._stats: dict[str, dict[str, Any]] = {}
        self._cond: asyncio.Condition | None = None

    def _get_cond(self) -> asyncio.Condition:
        if self._cond is None:
            self._cond = asyncio.Condition()
        return self._cond

    def _st(self, mid: str) -> dict[str, Any]:
        return self._stats.setdefault(
            mid,
            {"inflight": 0, "calls": 0, "fail": 0, "tok": 0, "sec": 0.0, "bad_until": 0.0, "last_error": ""},
        )

    def _ready_models(self) -> list[dict]:
        return [
            m for m in self.hub.store.models.values()
            if m.get("kind") != "mock" and m.get("base_url") and m.get("status") == "ready"
        ]

    def _candidates(self, ref: str, avoid: set[str]) -> list[dict]:
        """Ordered candidate models for a requested role, model id, or name."""
        now_t = time.time()
        ready = [m for m in self._ready_models() if m["id"] not in avoid and self._st(m["id"])["bad_until"] <= now_t]
        if not ready:
            return []
        ref_s = (ref or "deep").strip()
        ref_l = ref_s.lower()

        # 1. Exact hub model id match (plus same-role fleet backups for mid-run failover)
        by_id = next((m for m in ready if m["id"] == ref_s), None)
        if by_id is not None:
            role = (by_id.get("served_name") or "").lower()
            peers = [m for m in ready if m["id"] != by_id["id"] and (m.get("served_name") or "").lower() == role] if role in DEFAULT_CONC else []
            return [by_id] + peers

        # 2. Role match with configured fallbacks
        roles = [ref_l] + ROLE_FALLBACKS.get(ref_l, [])
        for r in roles:
            if r == "auto":
                continue
            hits = [m for m in ready if (m.get("served_name") or "").lower() == r]
            if hits:
                return hits

        # 3. Exact display name match
        by_name = [m for m in ready if (m.get("name") or "").lower() == ref_l]
        if by_name:
            return by_name

        # 4. Fallback for "auto" or any single-model box
        if ref_l == "auto":
            return ready
        return []

    async def acquire(self, ref: str, avoid: set[str], wait_s: float = 120.0) -> dict | None:
        """Pick the best available endpoint (biggest capacity -> least loaded -> local over remote)."""
        cond = self._get_cond()
        deadline = time.monotonic() + wait_s
        while True:
            async with cond:
                cands = self._candidates(ref, avoid)
                if not cands:
                    return None
                free = [m for m in cands if self._st(m["id"])["inflight"] < _conc_of(m)]
                if free:
                    chosen = min(
                        free,
                        key=lambda m: (
                            -_conc_of(m),
                            self._st(m["id"])["inflight"] / max(_conc_of(m), 1),
                            1 if _is_remote(m.get("base_url") or "") else 0,
                        ),
                    )
                    self._st(chosen["id"])["inflight"] += 1
                    return chosen
                rem = deadline - time.monotonic()
                if rem <= 0:
                    # Last resort: pick the least-loaded candidate rather than failing a caller on congestion
                    chosen = min(cands, key=lambda m: self._st(m["id"])["inflight"] / max(_conc_of(m), 1))
                    self._st(chosen["id"])["inflight"] += 1
                    return chosen
                try:
                    await asyncio.wait_for(cond.wait(), timeout=min(1.0, rem))
                except asyncio.TimeoutError:
                    pass

    async def release(self, mid: str) -> None:
        cond = self._get_cond()
        async with cond:
            st = self._st(mid)
            st["inflight"] = max(0, st["inflight"] - 1)
            cond.notify_all()

    def bench(self, mid: str, why: str) -> None:
        st = self._st(mid)
        st["bad_until"] = time.time() + BENCH_S
        st["fail"] += 1
        st["last_error"] = str(why)[:200]
        log.warning("fleet router benched %s for %.0fs: %s", mid, BENCH_S, st["last_error"])

    # ------------------------------------------------------------ virtual model helper

    def fleet_model(self, ref: str = "deep", *, only_if_pooled: bool = False) -> dict | None:
        """Return a virtual OpenAI model dict backed by this hub's `/api/fleet/v1` router.

        Returns None when no ready non-mock models match (so mock/demo mode keeps working untouched).
        With `only_if_pooled=True`, returns None unless >1 ready model serves `ref` (useful when a
        caller already has a specific model id and only wants pooling when multiple boxes exist).
        """
        cands = self._candidates(ref, set())
        if not cands:
            return None
        if only_if_pooled and len(cands) < 2:
            return None
        role = (ref or "deep").strip()
        if role in self.hub.store.models:
            role = (self.hub.store.models[role].get("served_name") or role)
        min_ctx = min(int(m.get("context_window") or 32768) for m in cands)
        extra = dict(cands[0].get("extra_body") or {})
        return {
            "id": f"fleet:{role}",
            "name": f"Fleet ({role}, {len(cands)} server{'s' if len(cands) != 1 else ''})",
            "kind": "chat",
            "base_url": f"http://127.0.0.1:{self.hub.cfg.port}/api/fleet/v1",
            "served_name": role,
            "api_key_env": "SABHA_AGENT_TOKEN",
            "context_window": min_ctx,
            "extra_body": extra,
            "status": "ready",
            "notes": f"fleet router over {len(cands)} ready endpoint(s)",
        }

    def should_route_model(self, model: dict | None) -> dict | None:
        """Given a store model (e.g., an agent's pinned model), return a fleet-routed wrapper
        whenever it is a real non-mock model serving a fleet role (deep/reader/s1) or when multiple
        ready models exist for its served_name."""
        if not model or model.get("kind") == "mock" or not model.get("base_url"):
            return None
        role = (model.get("served_name") or "").lower()
        if role not in DEFAULT_CONC:
            return None
        cands = self._candidates(role, set())
        if not cands:
            return None
        # Route through hub fleet whenever there are multiple endpoints OR the pinned model is remote/down
        if len(cands) > 1 or model.get("status") != "ready" or _is_remote(model.get("base_url") or ""):
            fm = self.fleet_model(role)
            if fm:
                fm["context_window"] = min(int(model.get("context_window") or fm["context_window"]), fm["context_window"])
                if model.get("extra_body"):
                    fm["extra_body"] = dict(model["extra_body"])
                return fm
        return None

    # ------------------------------------------------------------ status

    def status(self) -> dict:
        now_t = time.time()
        roles: dict[str, dict] = {}
        endpoints = []
        for m in self.hub.store.models.values():
            if m.get("kind") == "mock" or not m.get("base_url"):
                continue
            mid = m["id"]
            st = self._st(mid)
            conc = _conc_of(m)
            role = (m.get("served_name") or "custom").lower()
            ok = m.get("status") == "ready" and st["bad_until"] <= now_t
            ep = {
                "id": mid,
                "name": m.get("name"),
                "role": role,
                "remote": _is_remote(m.get("base_url") or ""),
                "status": m.get("status"),
                "ok": ok,
                "benched_s": max(0, int(st["bad_until"] - now_t)),
                "conc": conc,
                "inflight": st["inflight"],
                "calls": st["calls"],
                "fail": st["fail"],
                "tok": st["tok"],
                "tps": round(st["tok"] / st["sec"], 1) if st["sec"] > 0 else 0.0,
                "last_error": st["last_error"],
                "context_window": int(m.get("context_window") or 32768),
            }
            endpoints.append(ep)
            r = roles.setdefault(role, {"ready": 0, "total": 0, "conc": 0, "inflight": 0, "tps": 0.0})
            r["total"] += 1
            if ok:
                r["ready"] += 1
                r["conc"] += conc
            r["inflight"] += st["inflight"]
            r["tps"] = round(r["tps"] + ep["tps"], 1)

        local_gpus = [g for g in (read_boot(self.hub.cfg.data_dir).get("gpus") or []) if isinstance(g, dict)]
        remote_boxes = [b for b in self.hub.boxes.boxes.values() if b.get("status") == "up"]
        remote_gpus = sum(len(b.get("gpus") or []) for b in remote_boxes)
        return {
            "roles": roles,
            "endpoints": endpoints,
            "boxes_up": 1 + len(remote_boxes),
            "boxes_total": 1 + len(self.hub.boxes.boxes),
            "gpus_local": len(local_gpus),
            "gpus_remote": remote_gpus,
            "gpus_total": len(local_gpus) + remote_gpus,
            "total_conc": sum(r["conc"] for r in roles.values()),
            "total_inflight": sum(r["inflight"] for r in roles.values()),
        }

    # ------------------------------------------------------------ OpenAI HTTP handlers

    async def list_models(self) -> dict:
        seen = set()
        data = []
        now_i = int(time.time())
        for role in ("deep", "reader", "s1", "auto"):
            if self._candidates(role, set()):
                seen.add(role)
                data.append({"id": role, "object": "model", "created": now_i, "owned_by": "sabha-fleet"})
        for m in self._ready_models():
            for key in (m.get("served_name"), m["id"]):
                if key and key not in seen:
                    seen.add(key)
                    data.append({"id": key, "object": "model", "created": now_i, "owned_by": "sabha-fleet"})
        return {"object": "list", "data": data}

    async def chat_completions(self, request: web.Request, body: dict) -> web.StreamResponse:
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            raise ApiError(400, "messages must be a list")
        if self.hub.http is None:
            raise ApiError(503, "hub HTTP client is not started")
        req_model = str(body.get("model") or "deep")
        want_stream = bool(body.get("stream"))
        avoid: set[str] = set()
        last_err = "no ready model in the fleet"
        last_status = 503

        for _attempt in range(4):
            model = await self.acquire(req_model, avoid)
            if model is None:
                break
            mid = model["id"]
            base = (model.get("base_url") or "").rstrip("/")
            remote = _is_remote(base)
            out_body = dict(body)
            out_body["model"] = model.get("served_name") or model.get("name")
            extra = model.get("extra_body")
            if isinstance(extra, dict):
                for k, v in extra.items():
                    if k not in out_body and k not in ("model", "messages", "stream"):
                        out_body[k] = v
            use_upstream_stream = want_stream or remote
            if use_upstream_stream:
                out_body["stream"] = True
                out_body.setdefault("stream_options", {"include_usage": True})
            headers = {"Content-Type": "application/json", **auth_headers(model)}
            t0 = time.time()
            try:
                timeout = aiohttp.ClientTimeout(total=None, sock_connect=12, sock_read=600)
                up = await self.hub.http.post(base + "/chat/completions", json=out_body, headers=headers, timeout=timeout)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                await self.release(mid)
                last_err = f"{model.get('name')}: {type(e).__name__}: {e}"
                last_status = 502
                self.bench(mid, last_err)
                avoid.add(mid)
                continue

            if up.status in FAILOVER_STATUS:
                detail = (await up.text())[:300]
                up.close()
                await self.release(mid)
                last_err = f"{model.get('name')} HTTP {up.status}: {detail}"
                last_status = up.status if up.status in (429, 502, 503, 504) else 502
                self.bench(mid, last_err)
                avoid.add(mid)
                continue

            if up.status != 200:
                detail = await up.read()
                ctype = up.headers.get("Content-Type", "application/json")
                status = up.status
                up.close()
                await self.release(mid)
                return web.Response(body=detail, status=status, content_type=ctype.split(";")[0])

            try:
                if want_stream:
                    resp = web.StreamResponse(
                        status=200,
                        headers={
                            "Content-Type": up.headers.get("Content-Type", "text/event-stream"),
                            "Cache-Control": "no-cache",
                            "X-Accel-Buffering": "no",
                            "X-Sabha-Endpoint": str(model.get("name") or mid)[:80],
                        },
                    )
                    await resp.prepare(request)
                    tok = 0
                    buf = b""
                    async with up:
                        async for chunk in up.content.iter_any():
                            await resp.write(chunk)
                            buf += chunk
                            if len(buf) > 4096:
                                *lines, buf = buf.split(b"\n")
                                tok = _extract_usage_tokens(lines, tok)
                        if buf:
                            tok = _extract_usage_tokens(buf.split(b"\n"), tok)
                    await resp.write_eof()
                    self._record_ok(mid, t0, tok)
                    return resp

                if remote and "text/event-stream" in (up.headers.get("Content-Type") or ""):
                    async with up:
                        obj = await _reassemble_sse(up, out_body["model"])
                    tok = int((obj.get("usage") or {}).get("completion_tokens") or 0)
                    self._record_ok(mid, t0, tok)
                    return web.json_response(obj, headers={"X-Sabha-Endpoint": str(model.get("name") or mid)[:80]})

                async with up:
                    raw = await up.read()
                tok = 0
                try:
                    tok = int((json.loads(raw).get("usage") or {}).get("completion_tokens") or 0)
                except ValueError:
                    pass
                self._record_ok(mid, t0, tok)
                return web.Response(
                    body=raw,
                    status=200,
                    content_type="application/json",
                    headers={"X-Sabha-Endpoint": str(model.get("name") or mid)[:80]},
                )
            finally:
                await self.release(mid)

        raise ApiError(last_status, f"fleet router: {last_err}")

    def _record_ok(self, mid: str, t0: float, tok: int) -> None:
        st = self._st(mid)
        st["calls"] += 1
        st["tok"] += max(0, int(tok))
        st["sec"] += max(0.0, time.time() - t0)
        st["last_error"] = ""


def _extract_usage_tokens(lines: list[bytes], cur: int) -> int:
    for raw in lines:
        s = raw.decode("utf-8", "replace").strip()
        if not s.startswith("data:") or "usage" not in s:
            continue
        try:
            u = json.loads(s[5:].strip()).get("usage") or {}
            c = int(u.get("completion_tokens") or 0)
            if c > cur:
                cur = c
        except (ValueError, TypeError, AttributeError):
            pass
    return cur


async def _reassemble_sse(up: aiohttp.ClientResponse, model_name: str) -> dict:
    """Turn a remote SSE stream back into a standard non-streaming OpenAI chat completion JSON."""
    content_parts: list[str] = []
    reason_parts: list[str] = []
    tool_acc: dict[int, dict] = {}
    usage: dict = {}
    finish = "stop"
    cid = f"chatcmpl-fleet-{int(time.time())}"
    buf = b""
    async for chunk in up.content.iter_any():
        buf += chunk
        *lines, buf = buf.split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                ev = json.loads(payload)
            except ValueError:
                continue
            if ev.get("id"):
                cid = ev["id"]
            if isinstance(ev.get("usage"), dict):
                usage = ev["usage"]
            for ch in (ev.get("choices") or [])[:1]:
                delta = ch.get("delta") or {}
                if isinstance(delta.get("content"), str):
                    content_parts.append(delta["content"])
                r = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(r, str):
                    reason_parts.append(r)
                for j, tc in enumerate(delta.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    idx = tc.get("index", j) if isinstance(tc.get("index"), int) else j
                    a = tool_acc.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        a["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name") and not a["function"]["name"]:
                        a["function"]["name"] = fn["name"]
                    if isinstance(fn.get("arguments"), str):
                        a["function"]["arguments"] += fn["arguments"]
                    elif isinstance(fn.get("arguments"), dict):
                        a["function"]["arguments"] = json.dumps(fn["arguments"])
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
    msg: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if reason_parts:
        msg["reasoning_content"] = "".join(reason_parts)
    tcalls = [a for _, a in sorted(tool_acc.items()) if a["function"]["name"]]
    if tcalls:
        msg["tool_calls"] = tcalls
    return {
        "id": cid,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_name,
        "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
        "usage": usage,
    }


def add_routes(router, hub_of, body_of) -> None:
    async def status(request):
        return web.json_response(hub_of(request).router.status())

    async def list_models(request):
        return web.json_response(await hub_of(request).router.list_models())

    async def chat(request):
        body = await body_of(request)
        return await hub_of(request).router.chat_completions(request, body)

    router.add_get("/api/fleet/status", status)
    router.add_get("/api/fleet/v1/models", list_models)
    router.add_post("/api/fleet/v1/chat/completions", chat)
