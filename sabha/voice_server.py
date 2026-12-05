"""Sabha's voice server: speech to text and text to speech on the box's GPUs (PROTOCOL.md section 25).

Runs in its own venv (/opt/voice, scripts/voice_setup.sh) so its torch never touches vLLM's:

    /opt/voice/bin/python sabha/voice_server.py --port 8009

Engines (each loads on first use, on the GPU with the most free memory, else the CPU):
    kokoro       Kokoro-82M, Apache 2.0. Tiny and fast; 20+ voices in American and British English and Hindi.
    chatterbox   Resemble AI's Chatterbox (Turbo when installed), MIT. The most human-sounding of the two:
                 emotion control (exaggeration) and a voice cloned from a 10-second clip.
    whisper      openai/whisper-large-v3-turbo through transformers: speech to text, 99 languages.

HTTP (localhost only; the hub proxies it behind the token):
    GET  /health              engines, devices, voices
    POST /load {engine}       load an engine now
    POST /tts  {text, engine, voice, speed, exaggeration, format}   -> audio (mp3 or wav), X-Audio-Seconds header
    POST /stt?lang=xx         raw audio (webm/ogg/wav/mp3) -> {text, seconds, gen_s}
    POST /clone?name=NAME     raw audio -> a chatterbox voice "clone:NAME"
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import web

VOICES_DIR = Path(os.environ.get("SABHA_VOICE_DIR", "/kaggle/working/sabha_data/voice"))
KOKORO_VOICES = [
    ("af_heart", "Heart", "en-US", "f"), ("af_bella", "Bella", "en-US", "f"), ("af_nicole", "Nicole", "en-US", "f"),
    ("af_sarah", "Sarah", "en-US", "f"), ("af_sky", "Sky", "en-US", "f"), ("am_michael", "Michael", "en-US", "m"),
    ("am_adam", "Adam", "en-US", "m"), ("am_fenrir", "Fenrir", "en-US", "m"), ("am_puck", "Puck", "en-US", "m"),
    ("bf_emma", "Emma", "en-GB", "f"), ("bf_isabella", "Isabella", "en-GB", "f"), ("bm_george", "George", "en-GB", "m"),
    ("bm_fable", "Fable", "en-GB", "m"), ("hf_alpha", "Alpha", "hi", "f"), ("hf_beta", "Beta", "hi", "f"),
    ("hm_omega", "Omega", "hi", "m"), ("hm_psi", "Psi", "hi", "m"),
]
NEED_MB = {"kokoro": 700, "chatterbox": 3200, "whisper": 2200}


def pick_device(need_mb: int) -> str:
    try:
        import torch
        if not torch.cuda.is_available():
            return "cpu"
        best, free_best = None, 0
        for i in range(torch.cuda.device_count()):
            free, _total = torch.cuda.mem_get_info(i)
            if free > free_best:
                best, free_best = i, free
        if best is not None and free_best / 2**20 >= need_mb:
            return f"cuda:{best}"
    except Exception:
        pass
    return "cpu"


class Engine:
    name = ""
    sr = 24000

    def __init__(self):
        self.model = None
        self.device = ""
        self.error = ""
        self.lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self.loaded_s = 0.0

    def ensure(self) -> None:
        with self.lock:
            if self.model is not None:
                return
            t0 = time.time()
            self.device = os.environ.get(f"SABHA_VOICE_{self.name.upper()}_DEVICE") or pick_device(NEED_MB[self.name])
            try:
                self.load()
                self.error = ""
            except Exception as ex:
                self.error = f"{type(ex).__name__}: {ex}"[:400]
                raise
            self.loaded_s = round(time.time() - t0, 1)

    def info(self) -> dict:
        return {"loaded": self.model is not None, "device": self.device, "error": self.error, "load_s": self.loaded_s}


class Kokoro(Engine):
    name = "kokoro"

    def load(self) -> None:
        from kokoro import KPipeline
        self.KPipeline = KPipeline
        self.pipes = {}
        self.model = self._pipe("a")

    def _pipe(self, lang: str):
        if lang not in self.pipes:
            self.pipes[lang] = self.KPipeline(lang_code=lang, device=self.device, repo_id="hexgrad/Kokoro-82M")
        return self.pipes[lang]

    def synth(self, text: str, voice: str = "af_heart", speed: float = 1.0, **_) -> np.ndarray:
        self.ensure()
        voice = voice if any(v[0] == voice for v in KOKORO_VOICES) else "af_heart"
        with self._infer_lock:
            pipe = self._pipe(voice[0])
            parts = [np.asarray(r.audio.cpu() if hasattr(r.audio, "cpu") else r.audio, dtype=np.float32)
                     for r in pipe(text, voice=voice, speed=float(speed)) if r.audio is not None]
        return np.concatenate(parts) if parts else np.zeros(1, dtype=np.float32)


class Chatterbox(Engine):
    name = "chatterbox"

    def load(self) -> None:
        try:
            from chatterbox.tts_turbo import ChatterboxTurboTTS
            self.model = ChatterboxTurboTTS.from_pretrained(device=self.device)
            self.kind = "turbo"
        except Exception:
            from chatterbox.tts import ChatterboxTTS
            self.model = ChatterboxTTS.from_pretrained(device=self.device)
            self.kind = "standard"
        self.sr = getattr(self.model, "sr", 24000)

    def synth(self, text: str, voice: str = "", exaggeration: float = 0.5, cfg: float = 0.5, **_) -> np.ndarray:
        self.ensure()
        kw = {}
        if voice.startswith("clone:"):
            p = VOICES_DIR / f"{re.sub(r'[^A-Za-z0-9_-]', '', voice[6:])}.wav"
            if p.exists():
                kw["audio_prompt_path"] = str(p)
        if self.kind == "standard":
            kw.update(exaggeration=float(exaggeration), cfg_weight=float(cfg))
        with self._infer_lock:
            wav = self.model.generate(text, **kw)
        return np.asarray(wav.squeeze().cpu().numpy() if hasattr(wav, "cpu") else wav, dtype=np.float32)


class Whisper(Engine):
    name = "whisper"
    sr = 16000

    def load(self) -> None:
        import torch
        from transformers import pipeline
        dtype = torch.float16 if self.device.startswith("cuda") else torch.float32
        self.model = pipeline("automatic-speech-recognition", model=os.environ.get("SABHA_STT_MODEL", "openai/whisper-large-v3-turbo"),
                              torch_dtype=dtype, device=self.device)

    def transcribe(self, audio: np.ndarray, lang: str = "") -> str:
        self.ensure()
        kw = {"generate_kwargs": {"task": "transcribe", **({"language": lang} if lang else {})}}
        if len(audio) > 30 * 16000:
            kw["chunk_length_s"] = 30
        with self._infer_lock:
            out = self.model({"raw": audio, "sampling_rate": 16000}, **kw)
        return (out.get("text") or "").strip()


ENGINES = {"kokoro": Kokoro(), "chatterbox": Chatterbox(), "whisper": Whisper()}
HAS_MP3 = False


def decode(data: bytes) -> np.ndarray:
    """Any audio the browser sends (webm/opus, ogg, wav, mp3) -> 16 kHz mono float32, through ffmpeg."""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
                       input=data, capture_output=True, timeout=60)
    if p.returncode != 0:
        raise ValueError("could not decode the audio: " + p.stderr.decode(errors="replace")[-200:])
    return np.frombuffer(p.stdout, dtype=np.float32)


def encode(audio: np.ndarray, sr: int, fmt: str) -> tuple[bytes, str]:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, np.clip(audio, -1, 1), sr, format="WAV", subtype="PCM_16")
    wav = buf.getvalue()
    if fmt == "mp3" and HAS_MP3:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-b:a", "64k", "-f", "mp3", "pipe:1"],
                           input=wav, capture_output=True, timeout=60)
        if p.returncode == 0:
            return p.stdout, "audio/mpeg"
    return wav, "audio/wav"


def voices() -> dict:
    clones = sorted(p.stem for p in VOICES_DIR.glob("*.wav")) if VOICES_DIR.is_dir() else []
    return {"kokoro": [{"id": v, "name": n, "lang": l, "gender": g} for v, n, l, g in KOKORO_VOICES],
            "chatterbox": [{"id": "", "name": "Default", "lang": "en"}] + [{"id": f"clone:{c}", "name": f"{c} (cloned)", "lang": "en"} for c in clones]}


async def health(request):
    import importlib.util
    avail = {k: importlib.util.find_spec(m) is not None for k, m in (("kokoro", "kokoro"), ("chatterbox", "chatterbox"), ("whisper", "transformers"))}
    return web.json_response({"engines": {k: {**e.info(), "installed": avail[k]} for k, e in ENGINES.items()},
                              "voices": voices(), "mp3": HAS_MP3})


async def load(request):
    b = await request.json()
    e = ENGINES.get(str(b.get("engine")))
    if e is None:
        return web.json_response({"error": "unknown engine"}, status=400)
    try:
        await asyncio.to_thread(e.ensure)
    except Exception as ex:
        return web.json_response({"error": str(ex)[:300]}, status=500)
    return web.json_response(e.info())


async def tts(request):
    b = await request.json()
    text = str(b.get("text") or "").strip()[:4000]
    if not text:
        return web.json_response({"error": "text is empty"}, status=400)
    name = str(b.get("engine") or "kokoro")
    e = ENGINES.get(name)
    if e is None or name == "whisper":
        return web.json_response({"error": "engine must be kokoro or chatterbox"}, status=400)
    t0 = time.time()
    try:
        audio = await asyncio.to_thread(e.synth, text, voice=str(b.get("voice") or ("af_heart" if name == "kokoro" else "")),
                                        speed=float(b.get("speed") or 1.0), exaggeration=float(b.get("exaggeration") or 0.5),
                                        cfg=float(b.get("cfg") or 0.5))
    except Exception as ex:
        return web.json_response({"error": f"{type(ex).__name__}: {ex}"[:300]}, status=500)
    data, ctype = await asyncio.to_thread(encode, audio, e.sr, str(b.get("format") or "mp3"))
    return web.Response(body=data, content_type=ctype, headers={"X-Audio-Seconds": f"{len(audio) / e.sr:.2f}",
                                                                "X-Gen-Seconds": f"{time.time() - t0:.2f}"})


async def stt(request):
    data = await request.read()
    if not data:
        return web.json_response({"error": "no audio"}, status=400)
    t0 = time.time()
    try:
        audio = await asyncio.to_thread(decode, data)
        text = await asyncio.to_thread(ENGINES["whisper"].transcribe, audio, request.query.get("lang", ""))
    except Exception as ex:
        return web.json_response({"error": f"{type(ex).__name__}: {ex}"[:300]}, status=500)
    return web.json_response({"text": text, "seconds": round(len(audio) / 16000, 2), "gen_s": round(time.time() - t0, 2)})


async def clone(request):
    name = re.sub(r"[^A-Za-z0-9_-]", "", request.query.get("name", ""))[:40] or "me"
    data = await request.read()
    try:
        audio = await asyncio.to_thread(decode, data)
    except Exception as ex:
        return web.json_response({"error": str(ex)[:300]}, status=400)
    if len(audio) < 5 * 16000:
        return web.json_response({"error": "record at least 5 seconds (10 is better)"}, status=400)
    import soundfile as sf
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    sf.write(str(VOICES_DIR / f"{name}.wav"), audio[: 20 * 16000], 16000)
    return web.json_response({"voice": f"clone:{name}", "seconds": round(min(len(audio), 20 * 16000) / 16000, 1)})


def main() -> int:
    global HAS_MP3
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8009)
    ap.add_argument("--preload", default="kokoro,whisper", help="engines to load at start (comma list, or none)")
    a = ap.parse_args()
    if shutil.which("ffmpeg"):
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
        HAS_MP3 = "libmp3lame" in enc
    for name in [x for x in a.preload.split(",") if x in ENGINES]:
        try:
            ENGINES[name].ensure()
            print(f"[voice] {name} ready on {ENGINES[name].device} in {ENGINES[name].loaded_s} s", flush=True)
        except Exception as ex:
            print(f"[voice] {name} failed: {ex}", flush=True)
    app = web.Application(client_max_size=40 * 2**20)
    app.router.add_get("/health", health)
    app.router.add_post("/load", load)
    app.router.add_post("/tts", tts)
    app.router.add_post("/stt", stt)
    app.router.add_post("/clone", clone)
    print(f"[voice] listening on 127.0.0.1:{a.port}", flush=True)
    web.run_app(app, host="127.0.0.1", port=a.port, print=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
