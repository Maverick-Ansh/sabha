"""Voice, hub side (PROTOCOL.md section 25): the voice server's lifecycle, proxies behind the token, the owner's
voice settings, and Listen: any document or report as a spoken conversation between two hosts.

The voice server (sabha/voice_server.py) runs detached in /opt/voice, like the vLLM servers, so a hub restart
does not stop it. A box without it gets it from POST /api/voice/setup (scripts/voice_setup.sh, about 4 minutes).

Listen: the lead model writes a short two-host script from the text (Asha asks, Dev explains, numbers said the way
people say them), the voice server speaks every line in two voices, and the hub joins the lines into one mp3.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

import aiohttp
from aiohttp import web

from .talk import ChatError, stream_chat, strip_think
from .util import ApiError, new_id, now

log = logging.getLogger("sabha.voice")

PORT = int(os.environ.get("SABHA_VOICE_PORT", "8009"))
VENV_PY = os.environ.get("SABHA_VOICE_PY", "/opt/voice/bin/python")
APP = Path(__file__).resolve().parent.parent
SETTINGS_DEFAULT = {"engine": "kokoro", "voice": "af_heart", "speed": 1.0, "exaggeration": 0.5, "auto_speak": True,
                    "style": "natural", "stt_lang": "", "host_a": "af_heart", "host_b": "am_michael"}
STYLES = {
    "natural": "Speak like a friendly colleague in a real conversation.",
    "calm": "Speak calmly and slowly, like a patient teacher. Short sentences.",
    "energetic": "Speak with energy and warmth, like someone excited about the work.",
    "brief": "Answer in one or two short sentences. Nothing extra.",
}
VOICE_RULES = """

SPOKEN REPLY: the owner is talking to you by voice and will HEAR your reply, not read it.
- {style}
- Talk the way people talk: short sentences, plain words, contractions. One to four sentences unless they ask for more.
- No markdown at all: no lists, headings, tables, code, links, or ids in brackets. Say things out loud ("the report from this morning").
- Say numbers the way people say them ("about four point two million", "thirty-eight percent").
- It is fine to react first ("Hmm, good question.") and to ask one short question back."""

SCRIPT_PROMPT = """Turn this into a spoken conversation between two hosts, for the owner to listen to.
Asha is curious and asks the questions a smart listener would ask. Dev knows the material and explains it simply.
About {words} words in all. Open with what this is about and why it matters, cover the most important points with their
real numbers (said the way people say them out loud), and end with what to do next. Natural speech: short sentences,
reactions ("Wait, really?", "Right."), no markdown, no ids, no lists. Use ONLY facts from the text.

Reply with ONLY JSON lines, one per turn, like:
{{"who": "Asha", "text": "..."}}
{{"who": "Dev", "text": "..."}}

THE TEXT ({title}):
{text}"""


_WHO = re.compile(r'"(?:who|speaker|name|host|role)"\s*:\s*"([^"]+)"', re.I)
_TEXT = re.compile(r'"(?:text|line|says|content)"\s*:\s*"(.*)"\s*,?\s*(?:"\w+"\s*:\s*"[^"]*"\s*)?\}?\s*$', re.S | re.I)
_PLAIN = re.compile(r"^\W*(Asha|Dev)\W*\s*[:\-–—]\s*(.+)$", re.I)


def parse_script(reply: str) -> list[dict]:
    """The hosts' turns from what the model wrote. Seen on the box: every one of Dev's turns was lost because the
    text quoted a policy line with unescaped quotes (invalid JSON). Takes JSON lines, a JSON array, broken JSON
    objects (the text is cut out between its quotes), other key names, and plain "Dev: ..." lines."""
    reply = strip_think(reply or "").strip()
    reply = re.sub(r"^```\w*\s*|\s*```$", "", reply)
    turns: list[tuple[str, str]] = []
    try:  # a JSON array of turns
        arr = json.loads(reply)
        if isinstance(arr, list):
            for d in arr:
                if isinstance(d, dict):
                    who = next((str(d[k]) for k in ("who", "speaker", "name", "host", "role") if d.get(k)), "")
                    text = next((str(d[k]) for k in ("text", "line", "says", "content") if d.get(k)), "")
                    turns.append((who, text))
    except ValueError:
        pass
    if not turns:
        for chunk in re.split(r"\n(?=\s*\[?\s*\{)|(?<=\})\s*,?\s*(?=\{)|\n(?=\W*(?:Asha|Dev)\W*\s*[:\-–—])", reply):
            c = chunk.strip().strip("[],").strip()
            if not c:
                continue
            if c.startswith("{"):
                try:
                    d = json.loads(c)
                    if isinstance(d, dict):
                        who = next((str(d[k]) for k in ("who", "speaker", "name", "host", "role") if d.get(k)), "")
                        text = next((str(d[k]) for k in ("text", "line", "says", "content") if d.get(k)), "")
                        turns.append((who, text))
                        continue
                except ValueError:
                    pass
                w, t = _WHO.search(c), _TEXT.search(c)
                if t:
                    turns.append((w.group(1) if w else "", t.group(1).replace('\\"', '"')))
                continue
            m = _PLAIN.match(c)
            if m:
                turns.append((m.group(1), m.group(2)))
    out, last = [], "Dev"
    for who, text in turns:
        text = speakable(text).strip()
        if not text:
            continue
        w = who.strip().lower()
        who = "Dev" if w.startswith("d") else "Asha" if w.startswith("a") else ("Asha" if last == "Dev" else "Dev")
        out.append({"who": who, "text": text[:600]})
        last = who
    return out


def speakable(text: str) -> str:
    """Markdown and bracket ids out, so the voice reads prose."""
    t = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[[A-Za-z]*:?[\w./-]{3,}\]", " ", t)  # [F3a91c], [card:001-x/2301.08243]
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.M)
    t = re.sub(r"[*_~|>]+", "", t)
    t = re.sub(r"\$\$?([^$]+)\$\$?", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def join_wavs(parts: list[bytes], gap_s: float = 0.28) -> bytes:
    """PCM16 WAVs of one sample rate -> one WAV with a short pause between lines (stdlib only)."""
    frames, params = [], None
    for p in parts:
        with wave.open(io.BytesIO(p)) as w:
            if params is None:
                params = w.getparams()
            elif w.getframerate() != params.framerate:
                continue
            frames.append(w.readframes(w.getnframes()))
    if params is None:
        return b""
    silence = b"\x00\x00" * params.nchannels * int(params.framerate * gap_s)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams(params)
        w.writeframes(silence.join(frames))
    return out.getvalue()


class Voice:
    def __init__(self, hub):
        self.hub = hub
        self.home = Path(hub.cfg.data_dir) / "voice"
        (self.home / "listen").mkdir(parents=True, exist_ok=True)
        self.base = f"http://127.0.0.1:{PORT}"
        self.setup_proc: subprocess.Popen | None = None
        self.listens: dict[str, dict] = {}
        for p in sorted((self.home / "listen").glob("*.json")):
            if p.name.endswith(".script.json"):  # the script beside each audio is a list, not a record (it crashed the hub once)
                continue
            try:
                d = json.loads(p.read_text("utf-8"))
                if not isinstance(d, dict) or not d.get("id"):
                    continue
                if d.get("status") == "working":
                    d["status"], d["error"] = "failed", "the hub restarted while it was being made"
                self.listens[d["id"]] = d
            except (OSError, ValueError):
                pass

    # ------------------------------------------------------------ settings

    def settings(self) -> dict:
        try:
            d = json.loads((self.home / "settings.json").read_text("utf-8"))
        except (OSError, ValueError):
            d = {}
        return {**SETTINGS_DEFAULT, **{k: v for k, v in d.items() if k in SETTINGS_DEFAULT}}

    def put_settings(self, body: dict) -> dict:
        s = self.settings()
        for k, v in body.items():
            if k not in SETTINGS_DEFAULT:
                continue
            if k in ("speed", "exaggeration"):
                try:
                    v = max(0.25, min(float(v), 2.0))
                except (TypeError, ValueError):
                    continue
            elif k == "auto_speak":
                v = bool(v)
            elif k == "style" and v not in STYLES:
                continue
            else:
                v = str(v)[:80]
            s[k] = v
        (self.home / "settings.json").write_text(json.dumps(s, indent=1), "utf-8")
        return s

    def rules(self) -> str:
        return VOICE_RULES.format(style=STYLES.get(self.settings().get("style"), STYLES["natural"]))

    # ------------------------------------------------------------ the server

    def installed(self) -> bool:
        return os.path.exists(VENV_PY)

    async def health(self) -> dict | None:
        try:
            async with self.hub.http.get(self.base + "/health", timeout=aiohttp.ClientTimeout(total=4)) as r:
                return await r.json() if r.status == 200 else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def status(self) -> dict:
        h = await self.health()
        setting_up = self.setup_proc is not None and self.setup_proc.poll() is None
        log_tail = ""
        lp = self._log("voice_setup")
        if lp.exists():
            log_tail = lp.read_text("utf-8", errors="replace")[-600:]
        return {"installed": self.installed(), "running": h is not None, "setting_up": setting_up,
                "engines": (h or {}).get("engines", {}), "voices": (h or {}).get("voices", {}),
                "settings": self.settings(), "styles": list(STYLES), "setup_log": log_tail if setting_up or not h else ""}

    def _log(self, name: str) -> Path:
        d = Path(os.environ.get("SABHA_LOGS", "/kaggle/working/logs"))
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{name}.log"

    async def ensure(self) -> bool:
        """Start the voice server if it is installed and not running. True once it answers."""
        if await self.health():
            return True
        if not self.installed():
            return False
        logf = open(self._log("voice"), "ab")
        subprocess.Popen([VENV_PY, str(APP / "sabha" / "voice_server.py"), "--port", str(PORT)], stdout=logf, stderr=logf,
                         start_new_session=True, env={**os.environ, "SABHA_VOICE_DIR": str(self.home / "clones")})
        for _ in range(90):  # kokoro + whisper load: ~30-60 s the first time (downloads), seconds after
            await asyncio.sleep(2)
            if await self.health():
                return True
        return False

    def setup(self) -> dict:
        """Install the voice venv in the background (scripts/voice_setup.sh), then the server starts on its own."""
        if self.setup_proc is not None and self.setup_proc.poll() is None:
            return {"setting_up": True}
        script = APP / "scripts" / "voice_setup.sh"
        logf = open(self._log("voice_setup"), "wb")
        self.setup_proc = subprocess.Popen(["bash", str(script)], stdout=logf, stderr=logf, start_new_session=True)

        async def then_start():
            while self.setup_proc.poll() is None:
                await asyncio.sleep(5)
            if self.setup_proc.returncode == 0:
                await self.ensure()
        asyncio.get_running_loop().create_task(then_start())
        return {"setting_up": True}

    async def _post(self, path: str, *, json_body=None, data=None, timeout=180):
        if not await self.ensure():
            raise ApiError(503, "voice is not set up on this box yet: turn it on in Talk (about 4 minutes)")
        kw = {"json": json_body} if json_body is not None else {"data": data}
        try:
            async with self.hub.http.post(self.base + path, timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
                body = await r.read()
                if r.status != 200:
                    try:
                        msg = json.loads(body).get("error")
                    except ValueError:
                        msg = body[:200].decode(errors="replace")
                    raise ApiError(502 if r.status >= 500 else 400, f"voice: {msg}")
                return body, r.headers.get("Content-Type", ""), dict(r.headers)
        except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
            raise ApiError(502, f"voice server unreachable: {ex}")

    async def tts(self, body: dict) -> tuple[bytes, str, dict]:
        s = self.settings()
        req = {"text": speakable(str(body.get("text") or ""))[:4000], "engine": body.get("engine") or s["engine"],
               "voice": body.get("voice") if body.get("voice") is not None else s["voice"],
               "speed": body.get("speed") or s["speed"], "exaggeration": body.get("exaggeration") or s["exaggeration"],
               "format": body.get("format") or "mp3"}
        if not req["text"]:
            raise ApiError(400, "nothing to say")
        return await self._post("/tts", json_body=req)

    async def stt(self, data: bytes, lang: str = "") -> dict:
        lang = lang or self.settings().get("stt_lang") or ""
        body, _, _ = await self._post("/stt" + (f"?lang={lang}" if lang else ""), data=data, timeout=120)
        return json.loads(body)

    async def clone(self, data: bytes, name: str) -> dict:
        body, _, _ = await self._post(f"/clone?name={name}", data=data, timeout=60)
        return json.loads(body)

    async def load(self, engine: str) -> dict:
        body, _, _ = await self._post("/load", json_body={"engine": engine}, timeout=600)
        return json.loads(body)

    # ------------------------------------------------------------ Listen: a document as a conversation

    def _source_text(self, body: dict) -> tuple[str, str]:
        src = str(body.get("source") or "text")
        if src == "desk":
            jid = str(body.get("id") or "")
            self.hub.desk.job(jid)
            p = self.hub.desk.dir(jid) / "report.md"
            if not p.exists():
                raise ApiError(400, "this desk job has no report yet")
            return self.hub.desk.jobs[jid]["title"], p.read_text("utf-8", errors="replace")
        if src == "drive":
            e = self.hub.drive.get(str(body.get("id") or ""))
            if not e.get("text_path"):
                raise ApiError(400, "only documents (PDF, Word, text) can be listened to; for a table, run a desk job first")
            pages = json.loads(Path(e["text_path"]).read_text("utf-8"))
            return e["name"], "\n\n".join(p.get("text", "") for p in pages)
        text = str(body.get("text") or "").strip()
        if len(text) < 80:
            raise ApiError(400, "give at least a paragraph of text")
        return str(body.get("title") or "your text")[:120], text

    def listen_start(self, body: dict) -> dict:
        title, text = self._source_text(body)
        minutes = max(1.0, min(float(body.get("minutes") or 3), 12.0))
        lid = new_id("ls")
        rec = {"id": lid, "title": title, "source": body.get("source") or "text", "ref": body.get("id") or "",
               "minutes": minutes, "status": "working", "step": "writing the script", "created": now(),
               "error": "", "lines": 0, "done_lines": 0, "seconds": 0}
        self.listens[lid] = rec
        self._save_listen(rec)
        asyncio.get_running_loop().create_task(self._listen(rec, text))
        return rec

    def _save_listen(self, rec: dict) -> None:
        (self.home / "listen" / f"{rec['id']}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
        self.hub.bus.emit("voice.listen", rec, ephemeral=True)

    async def _listen(self, rec: dict, text: str) -> None:
        try:
            model = self.hub.nirmana._model_for("deep")
            if model is None or model.get("kind") == "mock":
                lines = [{"who": "Asha", "text": f"So what is {rec['title']} about?"},
                         {"who": "Dev", "text": speakable(text)[:400]}]
            else:
                prompt = SCRIPT_PROMPT.format(words=int(rec["minutes"] * 150), title=rec["title"], text=text[:24000])
                # no thinking: a reasoning model spent the whole budget thinking and wrote four lines
                quiet = {**model, "extra_body": {**(model.get("extra_body") or {}), "chat_template_kwargs": {"enable_thinking": False}}}
                reply, _, _ = await stream_chat(self.hub.http, quiet, [{"role": "user", "content": prompt}],
                                                max_tokens=int(rec["minutes"] * 400) + 600, timeout_s=900)
                (self.home / "listen" / f"{rec['id']}.raw.txt").write_text(reply or "", "utf-8")
                lines = parse_script(reply)
            if not lines:
                raise RuntimeError("the script came back empty")
            rec.update(step="speaking", lines=len(lines))
            self._save_listen(rec)
            s = self.settings()
            parts = []
            for i, ln in enumerate(lines):
                voice = s["host_b"] if ln["who"] == "Dev" else s["host_a"]
                engine = "kokoro" if not str(voice).startswith("clone:") and s["engine"] != "chatterbox" else s["engine"]
                wav, _, _ = await self._post("/tts", json_body={"text": ln["text"], "engine": engine, "voice": voice,
                                                               "speed": s["speed"], "format": "wav"})
                parts.append(wav)
                rec["done_lines"] = i + 1
                if i % 3 == 0:
                    self._save_listen(rec)
            joined = join_wavs(parts)
            out = self.home / "listen" / f"{rec['id']}.mp3"
            p = await asyncio.to_thread(subprocess.run, ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                                                         "-b:a", "80k", str(out)], input=joined, capture_output=True)
            if p.returncode != 0:  # no ffmpeg/mp3: keep the wav
                out = out.with_suffix(".wav")
                out.write_bytes(joined)
            with wave.open(io.BytesIO(joined)) as w:
                rec["seconds"] = round(w.getnframes() / w.getframerate(), 1)
            (self.home / "listen" / f"{rec['id']}.script.json").write_text(json.dumps(lines, ensure_ascii=False, indent=1), "utf-8")
            rec.update(status="done", step="", file=out.name)
        except (ApiError, ChatError, RuntimeError) as ex:
            rec.update(status="failed", error=str(ex)[:300])
        except Exception as ex:
            log.exception("listen %s", rec["id"])
            rec.update(status="failed", error=f"{type(ex).__name__}: {ex}"[:300])
        self._save_listen(rec)


def add_routes(router, hub_of, body_of) -> None:
    async def status(request):
        return web.json_response(await hub_of(request).voice.status())

    async def setup(request):
        v = hub_of(request).voice
        if v.installed():
            ok = await v.ensure()
            return web.json_response({"running": ok})
        return web.json_response(v.setup())

    async def put_settings(request):
        return web.json_response(hub_of(request).voice.put_settings(await body_of(request)))

    async def tts(request):
        data, ctype, headers = await hub_of(request).voice.tts(await body_of(request))
        return web.Response(body=data, content_type=ctype.split(";")[0] or "audio/mpeg",
                            headers={k: v for k, v in headers.items() if k.lower().startswith("x-audio") or k.lower().startswith("x-gen")})

    async def stt(request):
        return web.json_response(await hub_of(request).voice.stt(await request.read(), request.query.get("lang", "")))

    async def clone(request):
        name = re.sub(r"[^A-Za-z0-9_-]", "", request.query.get("name", "me"))[:40] or "me"
        return web.json_response(await hub_of(request).voice.clone(await request.read(), name))

    async def load(request):
        b = await body_of(request)
        return web.json_response(await hub_of(request).voice.load(str(b.get("engine") or "")))

    async def listen_start(request):
        return web.json_response(hub_of(request).voice.listen_start(await body_of(request)), status=201)

    async def listen_list(request):
        v = hub_of(request).voice
        return web.json_response({"listens": sorted(v.listens.values(), key=lambda d: -d.get("created", 0))})

    async def listen_audio(request):
        v = hub_of(request).voice
        rec = v.listens.get(request.match_info["id"])
        if rec is None or rec.get("status") != "done":
            raise ApiError(404, "no such audio (yet)")
        return web.FileResponse(v.home / "listen" / rec["file"], headers={"Cache-Control": "no-cache"})

    router.add_get("/api/voice", status)
    router.add_post("/api/voice/setup", setup)
    router.add_put("/api/voice/settings", put_settings)
    router.add_post("/api/voice/tts", tts)
    router.add_post("/api/voice/stt", stt)
    router.add_post("/api/voice/clone", clone)
    router.add_post("/api/voice/load", load)
    router.add_get("/api/voice/listen", listen_list)
    router.add_post("/api/voice/listen", listen_start)
    router.add_get("/api/voice/listen/{id}/audio", listen_audio)
