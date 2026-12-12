// Ira Pixar-3D Floating Living Portrait & Real-Time Emotion Lip-Sync Engine
// - Zero box/border: 7 pixel-locked transparent RGBA WebP frames floating directly on Sabha's canvas
// - Real neural voice (edge-tts MP3 -> Web Audio AnalyserNode amplitude lip-sync) + browser TTS fallback
// - Live emotion shifts mid-speech: excited / warm / think / focused / idle / blink / dreaming

const ASSETS = {
  idle: 'assets/ira/idle.webp',
  blink: 'assets/ira/blink.webp',
  talk: 'assets/ira/talk.webp',
  think: 'assets/ira/think.webp',
  warm: 'assets/ira/warm.webp',
  excited: 'assets/ira/excited.webp',
  focused: 'assets/ira/focused.webp',
  badge: 'assets/ira/badge.webp',
};

const QUIPS = [
  { text: 'Hey! Ready whenever you are — drop a voice brain-dump!', emo: 'warm' },
  { text: 'Need a repo analyzed, a paper read, or dinner spots?', emo: 'think' },
  { text: 'Let’s crush your list today — hit Speak anytime!', emo: 'excited' },
  { text: 'Say "remember that…" and I’ll lock it into memory.', emo: 'focused' },
  { text: 'Tap ✨ Dream anytime so I refine what I know about you.', emo: 'warm' },
];

// Classify a sentence/clause into an emotion so Ira's face shifts naturally while talking
export function detectEmotion(sentence) {
  const s = String(sentence || '').toLowerCase();
  if (/[!]|awesome|great|yay|let'?s go|amazing|love|excited|perfect|done|ship|ready|nice|sweet|crush|chillin|fantastic|boom/.test(s)) {
    return 'excited';
  }
  if (/[?]|hmm|wonder|maybe|let me|check|compare|option|scout|find|search|what if|curious/.test(s)) {
    return 'think';
  }
  if (/analyz|code|repo|bug|error|deadline|urgent|important|warning|schedule|remind|budget|strategy|focus|plan|task|priority/.test(s)) {
    return 'focused';
  }
  if (/hey|hello|hi |welcome|glad|remember|got it|sure|happy|here for you|good morning|good evening|care|dinner|home|friend|understood|noted/.test(s)) {
    return 'warm';
  }
  return 'idle';
}

// Build a proportional emotion timeline across sentences for a speech utterance
export function buildEmotionTimeline(text) {
  const clean = String(text || '').replace(/[#*_`>\[\]]+/g, '').replace(/\s+/g, ' ').trim();
  if (!clean) return [{ start: 0, end: 1, emo: 'warm' }];
  const parts = clean.split(/(?<=[.!?])\s+|,\s+(?=[a-z])/i).map((x) => x.trim()).filter(Boolean);
  if (!parts.length) return [{ start: 0, end: 1, emo: detectEmotion(clean) }];
  const totalChars = parts.reduce((acc, p) => acc + Math.max(8, p.length), 0);
  let cur = 0;
  return parts.map((p) => {
    const span = Math.max(8, p.length) / totalChars;
    const item = { start: cur, end: cur + span, emo: detectEmotion(p) };
    cur += span;
    return item;
  });
}

// Compact circular Pixar face avatar (for top nav tab, mobile tabbar, and chat bubbles)
export function iraAvatar(size = 24, state = 'idle') {
  const wrap = document.createElement('span');
  wrap.className = `ira-av ira-av-badge ira-av-${state}`;
  wrap.style.width = `${size}px`;
  wrap.style.height = `${size}px`;
  wrap.dataset.state = state;
  wrap.setAttribute('aria-hidden', 'true');

  const img = document.createElement('img');
  img.src = ASSETS.badge;
  img.alt = 'Ira';
  img.decoding = 'async';
  img.draggable = false;
  wrap.appendChild(img);

  wrap.setState = (next) => {
    const s = next || 'idle';
    wrap.dataset.state = s;
    wrap.className = `ira-av ira-av-badge ira-av-${s}`;
  };
  return wrap;
}

// Floating Pixar-3D Living Stage (NO BOX!) with 7 expression layers + audio-reactive lip-sync
export function createIraStage({ onPoke, onCaption, onEmotion, getContextQuip } = {}) {
  let state = 'idle'; // idle | listening | thinking | speaking | dreaming
  let activeEmotion = 'idle'; // idle | warm | excited | think | focused
  let alive = true;
  let raf = 0;
  let t0 = performance.now();

  // Natural life timers
  let nextBlinkAt = performance.now() + 2400 + Math.random() * 2500;
  let blinkUntil = 0;
  let doubleBlinkQueued = false;
  let nextGlanceAt = performance.now() + 9500 + Math.random() * 8000;
  let glanceUntil = 0;
  let glanceEmo = 'think';
  let nextSpontaneousAt = performance.now() + 18000 + Math.random() * 14000;
  let lipBurstUntil = 0;
  let wordPulseUntil = 0;
  let quipIdx = 0;

  // Live Web Audio AnalyserNode energy (0..1) + speech emotion timeline
  let liveEnergy = 0;
  let audioCtx = null;
  let analyser = null;
  let freqBuf = null;
  let currentAudio = null;
  let emotionTimeline = [];
  let speechStartMs = 0;
  let speechEstMs = 3000;

  // 3D pointer parallax
  let targetRx = 0, targetRy = 0, curRx = 0, curRy = 0;

  const root = document.createElement('div');
  root.className = 'ira-stage ira-st-idle';

  const aura = document.createElement('div');
  aura.className = 'ira-aura';

  const frame = document.createElement('div');
  frame.className = 'ira-stage-frame';
  frame.title = 'Tap Ira to chat';

  const puppet = document.createElement('div');
  puppet.className = 'ira-puppet';

  const layers = {};
  for (const key of ['idle', 'warm', 'focused', 'think', 'excited', 'talk', 'blink']) {
    const img = document.createElement('img');
    img.src = ASSETS[key];
    img.alt = 'Ira';
    img.className = `ira-layer ira-layer-${key}`;
    img.draggable = false;
    img.decoding = 'async';
    layers[key] = img;
    puppet.appendChild(img);
  }

  const stars = document.createElement('div');
  stars.className = 'ira-stars';
  stars.innerHTML = '<i>✦</i><i>✧</i><i>✦</i>';

  const eq = document.createElement('div');
  eq.className = 'ira-eq';
  eq.innerHTML = '<i></i><i></i><i></i><i></i><i></i>';

  frame.append(aura, puppet, stars, eq);
  root.appendChild(frame);

  function setEmotion(emo) {
    if (emo === activeEmotion) return;
    activeEmotion = emo;
    if (onEmotion) onEmotion(emo);
  }

  function sayCaption(text, emo = 'warm', ms = 5000, withLips = true) {
    if (!text) return;
    if (onCaption) onCaption(text, ms);
    setEmotion(emo || detectEmotion(text));
    if (withLips && state === 'idle') {
      lipBurstUntil = performance.now() + Math.min(2600, Math.max(1000, text.length * 34));
    }
  }

  frame.addEventListener('click', () => {
    frame.classList.remove('poked');
    void frame.offsetWidth;
    frame.classList.add('poked');
    const res = onPoke && onPoke();
    if (res && typeof res === 'string') {
      sayCaption(res, detectEmotion(res), 4800, true);
    }
  });

  function attachParallax(hostEl) {
    if (!hostEl || !matchMedia('(pointer: fine)').matches) return () => {};
    const onMove = (e) => {
      const r = hostEl.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const nx = ((e.clientX - r.left) / r.width - 0.5) * 2;
      const ny = ((e.clientY - r.top) / r.height - 0.5) * 2;
      targetRy = Math.max(-1, Math.min(1, nx)) * 9.0;
      targetRx = -Math.max(-1, Math.min(1, ny)) * 5.5;
    };
    const onLeave = () => { targetRx = 0; targetRy = 0; };
    hostEl.addEventListener('pointermove', onMove, { passive: true });
    hostEl.addEventListener('pointerleave', onLeave, { passive: true });
    return () => {
      hostEl.removeEventListener('pointermove', onMove);
      hostEl.removeEventListener('pointerleave', onLeave);
    };
  }

  function stopAudio() {
    if (currentAudio) {
      try { currentAudio.pause(); currentAudio.src = ''; } catch { /* ignore */ }
      currentAudio = null;
    }
    analyser = null;
    liveEnergy = 0;
    try { window.speechSynthesis && window.speechSynthesis.cancel(); } catch { /* ignore */ }
  }

  // Play real MP3 Blob with live Web Audio AnalyserNode lip-sync + emotion timeline
  async function playAudioBlob(blob, text, onDone) {
    stopAudio();
    emotionTimeline = buildEmotionTimeline(text);
    speechStartMs = performance.now();
    speechEstMs = Math.max(1800, text.length * 58);

    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    audio.crossOrigin = 'anonymous';
    currentAudio = audio;

    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        if (!audioCtx) audioCtx = new AC();
        if (audioCtx.state === 'suspended') await audioCtx.resume();
        const src = audioCtx.createMediaElementSource(audio);
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 256;
        analyser.smoothingTimeConstant = 0.45;
        freqBuf = new Uint8Array(analyser.frequencyBinCount);
        src.connect(analyser);
        analyser.connect(audioCtx.destination);
      }
    } catch {
      analyser = null;
    }

    const cleanup = () => {
      URL.revokeObjectURL(url);
      if (currentAudio === audio) currentAudio = null;
      analyser = null;
      liveEnergy = 0;
      emotionTimeline = [];
      setEmotion('idle');
      if (onDone) onDone();
    };
    audio.onloadedmetadata = () => {
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        speechEstMs = audio.duration * 1000;
      }
    };
    audio.onended = cleanup;
    audio.onerror = cleanup;
    try {
      await audio.play();
      speechStartMs = performance.now();
      return true;
    } catch {
      cleanup();
      return false;
    }
  }

  function startSpeechTimeline(text) {
    emotionTimeline = buildEmotionTimeline(text);
    speechStartMs = performance.now();
    speechEstMs = Math.max(1800, text.length * 60);
  }

  function clearSpeechTimeline() {
    emotionTimeline = [];
    setEmotion('idle');
  }

  function tick(nowMs) {
    if (!alive) return;
    const t = (nowMs - t0) / 1000;

    curRx += (targetRx - curRx) * 0.1;
    curRy += (targetRy - curRy) * 0.1;

    // Sample real audio amplitude if playing neural TTS MP3
    if (analyser && freqBuf && currentAudio && !currentAudio.paused) {
      analyser.getByteTimeDomainData(freqBuf);
      let sum = 0;
      for (let i = 0; i < freqBuf.length; i++) {
        const v = (freqBuf[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / freqBuf.length);
      liveEnergy = Math.min(1, Math.max(0, (rms - 0.018) * 5.2));
    } else {
      liveEnergy *= 0.8;
    }

    // Advance emotion along speech timeline when speaking
    if (state === 'speaking' && emotionTimeline.length) {
      let prog = (nowMs - speechStartMs) / Math.max(1200, speechEstMs);
      if (currentAudio && Number.isFinite(currentAudio.duration) && currentAudio.duration > 0) {
        prog = currentAudio.currentTime / currentAudio.duration;
      }
      prog = Math.max(0, Math.min(0.999, prog));
      const slot = emotionTimeline.find((s) => prog >= s.start && prog <= s.end) || emotionTimeline[emotionTimeline.length - 1];
      if (slot) setEmotion(slot.emo);
    }

    // Organic breathing + lively head expressiveness per emotion
    const isTalking = state === 'speaking' || nowMs < lipBurstUntil;
    const breathAmp = isTalking ? 0.015 : state === 'dreaming' ? 0.013 : 0.01;
    const breathSpeed = isTalking ? 2.5 : state === 'dreaming' ? 1.05 : 1.45;
    const breath = Math.sin(t * breathSpeed);
    const emoTilt = activeEmotion === 'think' ? 2.6 : activeEmotion === 'warm' ? -1.8 : activeEmotion === 'excited' ? -1.1 : 0;
    const sway = Math.sin(t * 0.72) * 1.1 + Math.sin(t * 1.31) * 0.45 + (isTalking ? Math.sin(t * 3.8) * 1.15 : 0);
    const bobY = -breath * 2.0 + (isTalking ? -liveEnergy * 2.8 - Math.abs(Math.sin(t * 5.5)) * 0.7 : 0);
    const leanScale = state === 'listening' ? 1.045 : activeEmotion === 'excited' ? 1.03 : isTalking ? 1.018 : 1.0;

    puppet.style.transform =
      `translate3d(0, ${bobY.toFixed(2)}px, 0) ` +
      `scale(${(leanScale * (1 + breath * breathAmp * 0.35)).toFixed(4)}, ${(leanScale * (1 + breath * breathAmp)).toFixed(4)}) ` +
      `rotate(${(sway + emoTilt).toFixed(2)}deg)`;

    frame.style.transform = `perspective(720px) rotateX(${curRx.toFixed(2)}deg) rotateY(${curRy.toFixed(2)}deg)`;

    // Compute target opacities across all 7 pixel-locked layers
    const op = { warm: 0, focused: 0, think: 0, excited: 0, talk: 0, blink: 0 };

    if (state === 'dreaming') {
      op.blink = 1;
    } else if (state === 'thinking') {
      op.think = 1;
      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 135;
        nextBlinkAt = nowMs + 3200 + Math.random() * 2800;
      }
      if (nowMs < blinkUntil) op.blink = 1;
    } else if (isTalking) {
      // Underlying emotion expression (warm / excited / think / focused)
      if (activeEmotion === 'warm') op.warm = 0.85;
      else if (activeEmotion === 'focused') op.focused = 0.88;
      else if (activeEmotion === 'think') op.think = 0.85;
      else if (activeEmotion === 'excited') op.excited = 0.82;

      // Mouth movement driven by REAL audio energy (or rhythmic syllable wave fallback)
      let mouth = liveEnergy;
      if (!analyser) {
        const wave = 0.5 + 0.5 * Math.sin(t * 14.5 + Math.sin(t * 5.3) * 1.7);
        mouth = Math.min(1, wave * 0.92 + (nowMs < wordPulseUntil ? 0.32 : 0));
      }
      if (activeEmotion === 'excited') {
        op.excited = Math.max(op.excited, mouth);
        op.talk = mouth * 0.45;
      } else {
        op.talk = mouth;
      }

      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 125;
        nextBlinkAt = nowMs + 3400 + Math.random() * 2800;
      }
      if (nowMs < blinkUntil) op.blink = 0.95;
    } else {
      // Idle / listening: organic blinks + occasional warm/curious micro-expressions + spontaneous quips
      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 135;
        if (!doubleBlinkQueued && Math.random() < 0.22) {
          doubleBlinkQueued = true;
          nextBlinkAt = nowMs + 275;
        } else {
          doubleBlinkQueued = false;
          nextBlinkAt = nowMs + 2600 + Math.random() * 3400;
        }
      }
      if (nowMs < blinkUntil) {
        op.blink = 1;
      } else if (state === 'idle') {
        if (nowMs >= nextGlanceAt) {
          glanceUntil = nowMs + 1800 + Math.random() * 1000;
          glanceEmo = Math.random() < 0.55 ? 'think' : 'warm';
          nextGlanceAt = nowMs + 10000 + Math.random() * 10000;
        }
        if (nowMs < glanceUntil) op[glanceEmo] = 0.92;

        if (nowMs >= nextSpontaneousAt) {
          nextSpontaneousAt = nowMs + 26000 + Math.random() * 18000;
          if (!document.hidden) {
            const ctxQ = getContextQuip && getContextQuip();
            const q = ctxQ || QUIPS[quipIdx++ % QUIPS.length];
            sayCaption(q.text, q.emo, 4800, true);
          }
        }
      } else if (state === 'listening') {
        op.warm = 0.65;
      }
    }

    for (const k of Object.keys(op)) {
      layers[k].style.opacity = op[k].toFixed(2);
    }

    raf = requestAnimationFrame(tick);
  }

  raf = requestAnimationFrame(tick);

  return {
    el: root,
    setState(next) {
      state = next || 'idle';
      root.className = `ira-stage ira-st-${state}`;
      root.dataset.state = state;
      if (state === 'speaking') lipBurstUntil = 0;
      if (state === 'idle') setEmotion('idle');
    },
    getState() { return state; },
    pulseWord() { wordPulseUntil = performance.now() + 185; },
    sayCaption,
    playAudioBlob,
    startSpeechTimeline,
    clearSpeechTimeline,
    stopAudio,
    attachParallax,
    destroy() {
      alive = false;
      stopAudio();
      cancelAnimationFrame(raf);
    },
  };
}
