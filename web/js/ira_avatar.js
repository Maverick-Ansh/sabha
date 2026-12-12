// Ira Companion Cast — Box-Free Floating Pixar-3D Portrait & LLM-Directed Emotion Lip-Sync Engine
// Supports 5 selectable Pixar-3D companions (Ira, Aria, Diya, Chloe, Sora), each with 7 pixel-locked
// transparent RGBA WebP frames, Web Audio AnalyserNode amplitude lip-sync, and real-time acting cues.

export const AVATAR_LIST = [
  { id: 'ira', name: 'Ira', role: 'Chief of Staff', voice: 'en-US-AvaMultilingualNeural',
    intro: '[warm] Hey! I am Ira. [excited] Ready to organize your day, run your agents, and crush your goals!' },
  { id: 'aria', name: 'Aria', role: 'Warm Confidante', voice: 'en-US-EmmaMultilingualNeural',
    intro: '[warm] Hey there, I am Aria! [think] Tell me what is on your mind, [excited] and let us turn it into a plan!' },
  { id: 'diya', name: 'Diya', role: 'Desi Executive', voice: 'en-IN-NeerjaExpressiveNeural',
    intro: '[warm] Namaste! I am Diya. [excited] Drop your whole list of tasks and watch how fast we get it done!' },
  { id: 'chloe', name: 'Chloe', role: 'Sharp Strategist', voice: 'en-GB-SoniaNeural',
    intro: '[focused] Hello, Chloe here. [think] Give me a repo, a paper, or a big goal, [warm] and I will map it out cleanly.' },
  { id: 'sora', name: 'Sora', role: 'Tech Wingwoman', voice: 'en-US-AriaNeural',
    intro: '[excited] Yo! Sora reporting in! [focused] Let us tear through some code, scout the web, and ship fast!' },
];

const VALID_AV = new Set(AVATAR_LIST.map((a) => a.id));
const TAG_RE = /\[(warm|excited|think|focused|idle|happy|curious)\]/gi;

export function avatarAsset(avatarId, frame) {
  const id = VALID_AV.has(avatarId) ? avatarId : 'ira';
  return `assets/ira/${id}/${frame}.webp`;
}

export function stripEmotionTags(text) {
  return String(text || '').replace(TAG_RE, '').replace(/\s{2,}/g, ' ').trim();
}

function normEmo(tag) {
  const t = String(tag || '').toLowerCase();
  if (t === 'happy' || t === 'excited') return 'excited';
  if (t === 'curious' || t === 'think') return 'think';
  if (t === 'focused') return 'focused';
  if (t === 'warm') return 'warm';
  return 'idle';
}

export function detectEmotion(sentence) {
  const s = String(sentence || '').toLowerCase();
  if (/[!]|awesome|great|yay|let'?s go|amazing|love|excited|perfect|done|ship|ready|nice|sweet|crush|chillin|fantastic|boom|yo!/.test(s)) {
    return 'excited';
  }
  if (/[?]|hmm|wonder|maybe|let me|check|compare|option|scout|find|search|what if|curious|peek/.test(s)) {
    return 'think';
  }
  if (/analyz|code|repo|bug|error|deadline|urgent|important|warning|schedule|remind|budget|strategy|focus|plan|task|priority|map/.test(s)) {
    return 'focused';
  }
  if (/hey|hello|hi |namaste|welcome|glad|remember|got it|sure|happy|here for you|good morning|good evening|care|dinner|home|friend|understood|noted/.test(s)) {
    return 'warm';
  }
  return 'idle';
}

// Parse inline LLM stage tags ([warm], [excited], [think], [focused]) OR sentence sentiment into a timeline
export function buildEmotionTimeline(rawText) {
  const src = String(rawText || '').trim();
  if (!src) return [{ start: 0, end: 1, emo: 'warm' }];

  // If the LLM included explicit acting tags, honor their exact beat positions!
  if (TAG_RE.test(src)) {
    TAG_RE.lastIndex = 0;
    const segs = [];
    let lastEmo = 'warm';
    let lastIdx = 0;
    let m;
    while ((m = TAG_RE.exec(src)) !== null) {
      const before = src.slice(lastIdx, m.index).replace(/[#*_`>\[\]]+/g, '').trim();
      if (before) segs.push({ text: before, emo: lastEmo });
      lastEmo = normEmo(m[1]);
      lastIdx = m.index + m[0].length;
    }
    const tail = src.slice(lastIdx).replace(/[#*_`>\[\]]+/g, '').trim();
    if (tail) segs.push({ text: tail, emo: lastEmo });
    if (segs.length) {
      const total = segs.reduce((a, b) => a + Math.max(8, b.text.length), 0);
      let cur = 0;
      return segs.map((s) => {
        const span = Math.max(8, s.text.length) / total;
        const item = { start: cur, end: cur + span, emo: s.emo };
        cur += span;
        return item;
      });
    }
  }

  const clean = stripEmotionTags(src).replace(/[#*_`>\[\]]+/g, '').replace(/\s+/g, ' ').trim();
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

const QUIPS = [
  { text: 'Hey! Ready whenever you are — drop a voice brain-dump!', emo: 'warm' },
  { text: 'Need a repo analyzed, a paper read, or dinner spots?', emo: 'think' },
  { text: 'Let’s crush your list today — hit Speak anytime!', emo: 'excited' },
  { text: 'Say "remember that…" and I’ll lock it into memory.', emo: 'focused' },
  { text: 'Tap ✨ Dream anytime so I refine what I know about you.', emo: 'warm' },
];

export function savedAvatarId() {
  try {
    const v = localStorage.getItem('sabha.ira.avatar') || 'ira';
    return VALID_AV.has(v) ? v : 'ira';
  } catch { return 'ira'; }
}

// Compact circular Pixar face avatar (for top nav tab, mobile tabbar, and chat bubbles)
export function iraAvatar(size = 24, state = 'idle', avatarId = null) {
  const id = VALID_AV.has(avatarId) ? avatarId : savedAvatarId();
  const wrap = document.createElement('span');
  wrap.className = `ira-av ira-av-badge ira-av-${state}`;
  wrap.style.width = `${size}px`;
  wrap.style.height = `${size}px`;
  wrap.dataset.state = state;
  wrap.dataset.avatar = id;
  wrap.setAttribute('aria-hidden', 'true');

  const img = document.createElement('img');
  img.src = avatarAsset(id, 'badge');
  img.alt = id;
  img.decoding = 'async';
  img.draggable = false;
  wrap.appendChild(img);

  wrap.setAvatar = (nextId) => {
    const cleanId = VALID_AV.has(nextId) ? nextId : 'ira';
    wrap.dataset.avatar = cleanId;
    img.src = avatarAsset(cleanId, 'badge');
  };
  wrap.setState = (next) => {
    const s = next || 'idle';
    wrap.dataset.state = s;
    wrap.className = `ira-av ira-av-badge ira-av-${s}`;
  };
  return wrap;
}

// Floating Pixar-3D Living Stage (NO BOX!) supporting instant avatar switching + 7 expression layers
export function createIraStage({ avatarId, onPoke, onCaption, onEmotion, getContextQuip } = {}) {
  let curAvatar = VALID_AV.has(avatarId) ? avatarId : savedAvatarId();
  let state = 'idle'; // idle | listening | thinking | speaking | dreaming
  let activeEmotion = 'idle'; // idle | warm | excited | think | focused
  let alive = true;
  let raf = 0;
  let t0 = performance.now();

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

  let liveEnergy = 0;
  let audioCtx = null;
  let analyser = null;
  let freqBuf = null;
  let currentAudio = null;
  let emotionTimeline = [];
  let speechStartMs = 0;
  let speechEstMs = 3000;

  let targetRx = 0, targetRy = 0, curRx = 0, curRy = 0;

  const root = document.createElement('div');
  root.className = 'ira-stage ira-st-idle';

  const aura = document.createElement('div');
  aura.className = 'ira-aura';

  const frame = document.createElement('div');
  frame.className = 'ira-stage-frame';
  frame.title = 'Tap to say hi!';

  const puppet = document.createElement('div');
  puppet.className = 'ira-puppet';

  const LAYER_KEYS = ['idle', 'warm', 'focused', 'think', 'excited', 'talk', 'blink'];
  const layers = {};
  for (const key of LAYER_KEYS) {
    const img = document.createElement('img');
    img.src = avatarAsset(curAvatar, key);
    img.alt = curAvatar;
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

  function setAvatar(nextId) {
    const id = VALID_AV.has(nextId) ? nextId : 'ira';
    if (id === curAvatar) return;
    curAvatar = id;
    try { localStorage.setItem('sabha.ira.avatar', id); } catch { /* ignore */ }
    for (const key of LAYER_KEYS) {
      layers[key].src = avatarAsset(id, key);
      layers[key].alt = id;
    }
    frame.classList.remove('poked');
    void frame.offsetWidth;
    frame.classList.add('poked');
    dispatchEvent(new CustomEvent('sabha-ira-avatar', { detail: { id } }));
  }

  function setEmotion(emo) {
    if (emo === activeEmotion) return;
    activeEmotion = emo;
    if (onEmotion) onEmotion(emo);
  }

  function sayCaption(text, emo = 'warm', ms = 5000, withLips = true) {
    const clean = stripEmotionTags(text);
    if (!clean) return;
    if (onCaption) onCaption(clean, ms);
    setEmotion(emo || detectEmotion(clean));
    if (withLips && state === 'idle') {
      lipBurstUntil = performance.now() + Math.min(2600, Math.max(1000, clean.length * 34));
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

  async function playAudioBlob(blob, rawText, onDone) {
    stopAudio();
    emotionTimeline = buildEmotionTimeline(rawText);
    speechStartMs = performance.now();
    speechEstMs = Math.max(1800, stripEmotionTags(rawText).length * 58);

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
        analyser.smoothingTimeConstant = 0.42;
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

  function startSpeechTimeline(rawText) {
    emotionTimeline = buildEmotionTimeline(rawText);
    speechStartMs = performance.now();
    speechEstMs = Math.max(1800, stripEmotionTags(rawText).length * 60);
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

    if (analyser && freqBuf && currentAudio && !currentAudio.paused) {
      analyser.getByteTimeDomainData(freqBuf);
      let sum = 0;
      for (let i = 0; i < freqBuf.length; i++) {
        const v = (freqBuf[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / freqBuf.length);
      liveEnergy = Math.min(1, Math.max(0, (rms - 0.016) * 5.6));
    } else {
      liveEnergy *= 0.8;
    }

    if (state === 'speaking' && emotionTimeline.length) {
      let prog = (nowMs - speechStartMs) / Math.max(1200, speechEstMs);
      if (currentAudio && Number.isFinite(currentAudio.duration) && currentAudio.duration > 0) {
        prog = currentAudio.currentTime / currentAudio.duration;
      }
      prog = Math.max(0, Math.min(0.999, prog));
      const slot = emotionTimeline.find((s) => prog >= s.start && prog <= s.end) || emotionTimeline[emotionTimeline.length - 1];
      if (slot) setEmotion(slot.emo);
    }

    const isTalking = state === 'speaking' || nowMs < lipBurstUntil;
    const breathAmp = isTalking ? 0.015 : state === 'dreaming' ? 0.013 : 0.01;
    const breathSpeed = isTalking ? 2.5 : state === 'dreaming' ? 1.05 : 1.45;
    const breath = Math.sin(t * breathSpeed);
    const emoTilt = activeEmotion === 'think' ? 2.8 : activeEmotion === 'warm' ? -2.0 : activeEmotion === 'excited' ? -1.2 : activeEmotion === 'focused' ? 0.6 : 0;
    const sway = Math.sin(t * 0.72) * 1.1 + Math.sin(t * 1.31) * 0.45 + (isTalking ? Math.sin(t * 3.8) * 1.2 : 0);
    const bobY = -breath * 2.0 + (isTalking ? -liveEnergy * 3.0 - Math.abs(Math.sin(t * 5.5)) * 0.7 : 0);
    const leanScale = state === 'listening' ? 1.045 : activeEmotion === 'excited' ? 1.032 : isTalking ? 1.018 : 1.0;

    puppet.style.transform =
      `translate3d(0, ${bobY.toFixed(2)}px, 0) ` +
      `scale(${(leanScale * (1 + breath * breathAmp * 0.35)).toFixed(4)}, ${(leanScale * (1 + breath * breathAmp)).toFixed(4)}) ` +
      `rotate(${(sway + emoTilt).toFixed(2)}deg)`;

    frame.style.transform = `perspective(720px) rotateX(${curRx.toFixed(2)}deg) rotateY(${curRy.toFixed(2)}deg)`;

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
      if (activeEmotion === 'warm') op.warm = 0.88;
      else if (activeEmotion === 'focused') op.focused = 0.9;
      else if (activeEmotion === 'think') op.think = 0.88;
      else if (activeEmotion === 'excited') op.excited = 0.84;

      let mouth = liveEnergy;
      if (!analyser) {
        const wave = 0.5 + 0.5 * Math.sin(t * 14.5 + Math.sin(t * 5.3) * 1.7);
        mouth = Math.min(1, wave * 0.92 + (nowMs < wordPulseUntil ? 0.32 : 0));
      }
      if (activeEmotion === 'excited') {
        op.excited = Math.max(op.excited, mouth);
        op.talk = mouth * 0.42;
      } else {
        op.talk = mouth;
      }

      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 125;
        nextBlinkAt = nowMs + 3400 + Math.random() * 2800;
      }
      if (nowMs < blinkUntil) op.blink = 0.95;
    } else {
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
    setAvatar,
    getAvatar() { return curAvatar; },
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
