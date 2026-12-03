#!/usr/bin/env bash
# Voice for Sabha (sabha/voice_server.py): its own venv at /opt/voice so its torch never touches vLLM's.
#   Kokoro-82M (fast, default) + Chatterbox (most human, voice cloning) for speech, Whisper large-v3-turbo to listen.
# About 4 minutes on a fresh Kaggle box. Safe to run again.
set -u
say() { echo "[voice-setup $(date +%H:%M:%S)] $*"; }
fail() { say "FAILED: $*"; exit 1; }
command -v espeak-ng >/dev/null 2>&1 || { say "espeak-ng (Kokoro's fallback for unknown words)"; (apt-get update -qq && apt-get install -y -qq espeak-ng) >/dev/null 2>&1 || say "no espeak-ng (fine for most text)"; }
command -v ffmpeg >/dev/null 2>&1 || { say "ffmpeg"; (apt-get install -y -qq ffmpeg) >/dev/null 2>&1 || fail "ffmpeg"; }
command -v uv >/dev/null 2>&1 || pip install -q uv >/dev/null 2>&1 || fail "pip install uv"
[ -x /opt/voice/bin/python ] || uv venv /opt/voice --python 3.12 >/dev/null 2>&1 || fail "uv venv"
say "chatterbox (brings torch)"
uv pip install --python /opt/voice/bin/python chatterbox-tts >/tmp/voice_pip.log 2>&1 || { tail -5 /tmp/voice_pip.log; say "chatterbox install failed: Kokoro only"; }
say "kokoro, whisper deps, aiohttp"
uv pip install --python /opt/voice/bin/python "kokoro>=0.9.4" soundfile aiohttp "misaki[en]" transformers torch >>/tmp/voice_pip.log 2>&1 \
  || { tail -5 /tmp/voice_pip.log; fail "kokoro install"; }
say "English sentence model for Kokoro (spaCy en_core_web_sm; without it Kokoro fails with E050)"
uv pip install --python /opt/voice/bin/python pip >>/tmp/voice_pip.log 2>&1
/opt/voice/bin/python -m spacy download en_core_web_sm >>/tmp/voice_pip.log 2>&1 || say "spaCy model download failed: Kokoro English may not load"
/opt/voice/bin/python -c "import torch, kokoro; print('torch', torch.__version__, 'cuda', torch.cuda.is_available())" || fail "import check"
echo VOICE_SETUP_OK
