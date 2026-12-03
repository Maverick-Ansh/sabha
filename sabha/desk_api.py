"""REST routes for the drive and desk jobs (PROTOCOL.md sections 23 and 24)."""

from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path

from aiohttp import web

from .util import ApiError, inside


def add_routes(router, hub_of, body_of) -> None:
    # ------------------------------------------------------------ drive

    async def drive_list(request):
        return web.json_response(hub_of(request).drive.list())

    async def drive_upload(request):
        """One chunk of an upload: ?name=&offset=&total=, the raw bytes as the body (at most 8 MB)."""
        q = request.query
        try:
            offset, total = int(q.get("offset", "0")), int(q.get("total", "0"))
        except ValueError:
            raise ApiError(400, "offset and total must be integers")
        name = q.get("name", "")
        if not name:
            raise ApiError(400, "name is required")
        data = await request.read()
        out = await asyncio.to_thread(hub_of(request).drive.put_chunk, name, offset, total, data)
        return web.json_response(out)

    async def drive_delete(request):
        await asyncio.to_thread(hub_of(request).drive.delete, request.match_info["name"])
        return web.json_response({"ok": True})

    async def drive_file(request):
        drive = hub_of(request).drive
        e = drive.get(request.match_info["name"])
        p = drive.path_of(e)
        if not p.exists():
            raise ApiError(404, "the file is not on this box (cloud only): sync first")
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{e["name"]}"'})

    async def drive_table(request):
        """First rows of one table (the app's preview)."""
        from . import desktools
        name = request.match_info["table"]
        try:
            limit = max(1, min(int(request.query.get("limit", "50")), 500))
        except ValueError:
            limit = 50
        cat = desktools.catalog()
        if not any(t["name"] == name for t in cat.get("tables", [])):
            raise ApiError(404, "no such table")
        res = await asyncio.to_thread(desktools.run_sql, f'SELECT * FROM "{name}" LIMIT {limit}', limit, 60, cat)
        return web.json_response(res)

    async def drive_sync(request):
        """Link the cloud copy (create the private dataset if needed), then pull what this box lacks."""
        sync = hub_of(request).drive.sync
        try:
            st = await asyncio.to_thread(sync.link)
            if not st.get("linked"):
                return web.json_response({"sync": st, "pulled": []})
            res = await asyncio.to_thread(sync.pull)
        except Exception as ex:
            sync.state["error"] = str(ex)[:300]
            raise ApiError(502, f"cloud sync failed: {str(ex)[:200]}")
        return web.json_response({"sync": sync.status(), **res})

    async def drive_reingest(request):
        drive = hub_of(request).drive
        drive.get(request.match_info["name"])
        drive.queue_ingest(request.match_info["name"])
        return web.json_response({"ok": True})

    # ------------------------------------------------------------ desk jobs

    async def desk_list(request):
        return web.json_response(hub_of(request).desk.list())

    async def desk_create(request):
        b = await body_of(request)
        return web.json_response(hub_of(request).desk.create(b), status=201)

    async def desk_get(request):
        return web.json_response(hub_of(request).desk.detail(request.match_info["id"]))

    async def desk_stop(request):
        b = await body_of(request)
        return web.json_response(hub_of(request).desk.stop(request.match_info["id"], str(b.get("how") or "finish")))

    async def desk_resume(request):
        b = await body_of(request)
        return web.json_response(hub_of(request).desk.resume(request.match_info["id"], b))

    async def desk_note(request):
        b = await body_of(request)
        return web.json_response(hub_of(request).desk.note(request.match_info["id"], b.get("text", "")))

    async def desk_delete(request):
        await hub_of(request).desk.delete(request.match_info["id"])
        return web.json_response({"ok": True})

    async def desk_file(request):
        desk = hub_of(request).desk
        desk.job(request.match_info["id"])
        root = desk.dir(request.match_info["id"]) / "work"
        target = (root / request.query.get("path", "")).resolve()
        if not inside(root.resolve(), target) or not target.is_file():
            raise ApiError(404, "no such file")
        return web.FileResponse(target, headers={"Content-Disposition": f'attachment; filename="{target.name}"'})

    async def desk_export(request):
        """report.md, findings, checks, rewards, tasks and every built file, as one zip."""
        desk = hub_of(request).desk
        jid = request.match_info["id"]
        desk.job(jid)
        d = desk.dir(jid)

        def build() -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for name in ("report.md", "findings.jsonl", "checks.json", "rewards.jsonl", "tasks.json", "job.json"):
                    if (d / name).exists():
                        z.write(d / name, name)
                out = d / "work" / "out"
                for p in out.rglob("*") if out.is_dir() else []:
                    if p.is_file() and p.stat().st_size < 200 * 2**20:
                        z.write(p, "out/" + p.relative_to(out).as_posix())
            return buf.getvalue()
        data = await asyncio.to_thread(build)
        return web.Response(body=data, content_type="application/zip",
                            headers={"Content-Disposition": f'attachment; filename="sabha-desk-{jid}.zip"'})

    async def desk_rewards(request):
        """Every task's reward across all jobs, as JSONL: the training data for RL on the workers (sabha/deskgym.py)."""
        desk = hub_of(request).desk

        def collect() -> str:
            parts = []
            for jd in sorted(desk.home.iterdir()) if desk.home.is_dir() else []:
                p = jd / "rewards.jsonl"
                if p.exists():
                    parts.append(p.read_text("utf-8", errors="replace").strip())
            return "\n".join(x for x in parts if x) + "\n"
        return web.Response(text=await asyncio.to_thread(collect), content_type="application/x-ndjson")

    router.add_get("/api/drive", drive_list)
    router.add_post("/api/drive/upload", drive_upload)
    router.add_post("/api/drive/sync", drive_sync)
    router.add_get("/api/drive/file/{name}", drive_file)
    router.add_post("/api/drive/file/{name}/ingest", drive_reingest)
    router.add_delete("/api/drive/file/{name}", drive_delete)
    router.add_get("/api/drive/table/{table}", drive_table)
    router.add_get("/api/desk", desk_list)
    router.add_post("/api/desk/jobs", desk_create)
    router.add_get("/api/desk/rewards", desk_rewards)
    router.add_get("/api/desk/jobs/{id}", desk_get)
    router.add_post("/api/desk/jobs/{id}/stop", desk_stop)
    router.add_post("/api/desk/jobs/{id}/resume", desk_resume)
    router.add_post("/api/desk/jobs/{id}/note", desk_note)
    router.add_delete("/api/desk/jobs/{id}", desk_delete)
    router.add_get("/api/desk/jobs/{id}/file", desk_file)
    router.add_get("/api/desk/jobs/{id}/export", desk_export)
