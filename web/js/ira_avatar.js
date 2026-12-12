// Ira Pixar-3D Living Portrait & Lip-Sync Engine
// Uses 4 pixel-locked 3D portrait frames (idle, blink, talk, think) + 60fps organic breathing,
// cursor 3D parallax, natural blinking, curious glances, spontaneous speech bubbles, and live lip-sync.

const ASSETS = {
  idle: 'assets/ira/idle.webp',
  blink: 'assets/ira/blink.webp',
  talk: 'assets/ira/talk.webp',
  think: 'assets/ira/think.webp',
  badge: 'assets/ira/badge.webp',
};

const QUIPS = [
  'Drop a voice brain-dump — I’ll split & schedule it all ✨',
  'Need a repo analyzed, a paper read, or dinner spots?',
  'Tap me or hit Speak anytime — I’m listening!',
  'Say "remember that…" to teach my long-term memory.',
  'Want me to ring your phone when tasks finish?',
  'Hit ✨ Dream anytime so I refine what I know about you.',
];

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

// Full Living 3D Interactive Stage for Ira's Hero Card
export function createIraStage({ onPoke, getContextQuip } = {}) {
  let state = 'idle'; // idle | listening | thinking | speaking | dreaming
  let alive = true;
  let raf = 0;
  let t0 = performance.now();

  // Timers for natural life
  let nextBlinkAt = performance.now() + 2400 + Math.random() * 2500;
  let blinkUntil = 0;
  let doubleBlinkQueued = false;
  let nextGlanceAt = performance.now() + 11000 + Math.random() * 9000;
  let glanceUntil = 0;
  let nextSpontaneousAt = performance.now() + 14000 + Math.random() * 14000;
  let lipBurstUntil = 0;
  let wordPulseUntil = 0;
  let quipHideTimer = 0;
  let quipIdx = 0;

  // 3D pointer parallax targets
  let targetRx = 0, targetRy = 0, curRx = 0, curRy = 0;
  let sheenX = 50, sheenY = 30;

  const root = document.createElement('div');
  root.className = 'ira-stage ira-st-idle';

  const frame = document.createElement('div');
  frame.className = 'ira-stage-frame';
  frame.title = 'Click Ira to say hi!';

  const puppet = document.createElement('div');
  puppet.className = 'ira-puppet';

  const mkLayer = (key) => {
    const img = document.createElement('img');
    img.src = ASSETS[key];
    img.alt = 'Ira';
    img.className = `ira-layer ira-layer-${key}`;
    img.draggable = false;
    img.decoding = 'async';
    return img;
  };

  const layerIdle = mkLayer('idle');
  const layerBlink = mkLayer('blink');
  const layerTalk = mkLayer('talk');
  const layerThink = mkLayer('think');
  puppet.append(layerIdle, layerThink, layerTalk, layerBlink);

  const sheen = document.createElement('div');
  sheen.className = 'ira-sheen';

  const rings = document.createElement('div');
  rings.className = 'ira-rings';
  rings.innerHTML = '<span></span><span></span>';

  const stars = document.createElement('div');
  stars.className = 'ira-stars';
  stars.innerHTML = '<i>✦</i><i>✧</i><i>✦</i><i>·</i>';

  const eq = document.createElement('div');
  eq.className = 'ira-eq';
  eq.innerHTML = '<i></i><i></i><i></i><i></i><i></i>';

  frame.append(puppet, sheen, rings, stars, eq);

  const bubble = document.createElement('div');
  bubble.className = 'ira-bubble';
  bubble.setAttribute('aria-live', 'polite');

  root.append(frame, bubble);

  function showBubble(text, ms = 4200, withLips = true) {
    if (!text) return;
    bubble.textContent = text;
    bubble.classList.add('show');
    if (withLips && state === 'idle') {
      lipBurstUntil = performance.now() + Math.min(2600, Math.max(1100, text.length * 36));
    }
    clearTimeout(quipHideTimer);
    quipHideTimer = setTimeout(() => bubble.classList.remove('show'), ms);
  }

  function triggerSpontaneous() {
    if (state !== 'idle' || document.hidden) return;
    const custom = getContextQuip && getContextQuip();
    const line = custom || QUIPS[quipIdx++ % QUIPS.length];
    showBubble(line, 4400, true);
  }

  frame.addEventListener('click', () => {
    frame.classList.remove('poked');
    void frame.offsetWidth;
    frame.classList.add('poked');
    const custom = (onPoke && onPoke()) || (getContextQuip && getContextQuip()) || QUIPS[quipIdx++ % QUIPS.length];
    showBubble(custom, 4400, true);
  });

  // Smooth 3D tilt tracking pointer across hero area
  function attachParallax(hostEl) {
    if (!hostEl || !matchMedia('(pointer: fine)').matches) return () => {};
    const onMove = (e) => {
      const r = hostEl.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const nx = ((e.clientX - r.left) / r.width - 0.5) * 2; // -1..1
      const ny = ((e.clientY - r.top) / r.height - 0.5) * 2;
      targetRy = Math.max(-1, Math.min(1, nx)) * 8.5;
      targetRx = -Math.max(-1, Math.min(1, ny)) * 6.0;
      sheenX = 50 + nx * 36;
      sheenY = 35 + ny * 28;
    };
    const onLeave = () => {
      targetRx = 0;
      targetRy = 0;
      sheenX = 50;
      sheenY = 30;
    };
    hostEl.addEventListener('pointermove', onMove, { passive: true });
    hostEl.addEventListener('pointerleave', onLeave, { passive: true });
    return () => {
      hostEl.removeEventListener('pointermove', onMove);
      hostEl.removeEventListener('pointerleave', onLeave);
    };
  }

  function tick(nowMs) {
    if (!alive) return;
    const t = (nowMs - t0) / 1000;

    // Smoothly interpolate 3D parallax
    curRx += (targetRx - curRx) * 0.1;
    curRy += (targetRy - curRy) * 0.1;

    // Organic breathing + subtle head sway
    const breathAmp = state === 'speaking' ? 0.016 : state === 'dreaming' ? 0.014 : 0.011;
    const breathSpeed = state === 'speaking' ? 2.4 : state === 'dreaming' ? 1.1 : 1.5;
    const breath = Math.sin(t * breathSpeed);
    const sway = Math.sin(t * 0.68) * 1.15 + Math.sin(t * 1.23) * 0.45;
    const bobY = -breath * 2.1 + (state === 'speaking' ? Math.sin(t * 6.5) * 0.9 : 0);
    const leanScale = state === 'listening' ? 1.04 : state === 'speaking' ? 1.022 : 1.0;
    const tiltBias = state === 'thinking' ? 2.4 : 0;

    puppet.style.transform =
      `translate3d(0, ${bobY.toFixed(2)}px, 0) ` +
      `scale(${(leanScale * (1 + breath * breathAmp * 0.4)).toFixed(4)}, ${(leanScale * (1 + breath * breathAmp)).toFixed(4)}) ` +
      `rotate(${(sway + tiltBias).toFixed(2)}deg)`;

    frame.style.transform = `perspective(720px) rotateX(${curRx.toFixed(2)}deg) rotateY(${curRy.toFixed(2)}deg)`;
    sheen.style.background = `radial-gradient(circle at ${sheenX.toFixed(1)}% ${sheenY.toFixed(1)}%, rgba(255,235,255,0.22), rgba(154,134,255,0.06) 40%, transparent 70%)`;

    // Determine target layer opacities
    let opBlink = 0;
    let opTalk = 0;
    let opThink = 0;

    if (state === 'dreaming') {
      opBlink = 1;
    } else if (state === 'thinking') {
      opThink = 1;
      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 135;
        nextBlinkAt = nowMs + 3200 + Math.random() * 2800;
      }
      if (nowMs < blinkUntil) opBlink = 1;
    } else if (state === 'speaking' || nowMs < lipBurstUntil) {
      // Dynamic syllable lip-sync oscillator + real SpeechSynthesis word pulse boost
      const wave = 0.5 + 0.5 * Math.sin(t * 14.5 + Math.sin(t * 5.2) * 1.6);
      const wordBoost = nowMs < wordPulseUntil ? 0.35 : 0;
      opTalk = Math.min(1, Math.max(0, wave * 0.95 + wordBoost));
      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 120;
        nextBlinkAt = nowMs + 3500 + Math.random() * 3000;
      }
      if (nowMs < blinkUntil) opBlink = 0.95;
    } else {
      // Idle or listening: natural randomized blinks + occasional curious glances + spontaneous check-ins
      if (nowMs >= nextBlinkAt) {
        blinkUntil = nowMs + 135;
        if (!doubleBlinkQueued && Math.random() < 0.22) {
          doubleBlinkQueued = true;
          nextBlinkAt = nowMs + 280;
        } else {
          doubleBlinkQueued = false;
          nextBlinkAt = nowMs + 2600 + Math.random() * 3400;
        }
      }
      if (nowMs < blinkUntil) {
        opBlink = 1;
      } else if (state === 'idle') {
        if (nowMs >= nextGlanceAt) {
          glanceUntil = nowMs + 1700 + Math.random() * 900;
          nextGlanceAt = nowMs + 12000 + Math.random() * 11000;
        }
        if (nowMs < glanceUntil) opThink = 1;

        if (nowMs >= nextSpontaneousAt) {
          nextSpontaneousAt = nowMs + 24000 + Math.random() * 18000;
          triggerSpontaneous();
        }
      }
    }

    layerBlink.style.opacity = opBlink.toFixed(2);
    layerTalk.style.opacity = opTalk.toFixed(2);
    layerThink.style.opacity = opThink.toFixed(2);

    raf = requestAnimationFrame(tick);
  }

  raf = requestAnimationFrame(tick);

  return {
    el: root,
    setState(next) {
      state = next || 'idle';
      root.className = `ira-stage ira-st-${state}`;
      root.dataset.state = state;
      if (state === 'speaking') {
        lipBurstUntil = 0;
      }
    },
    getState() { return state; },
    pulseWord() { wordPulseUntil = performance.now() + 180; },
    sayBubble: showBubble,
    attachParallax,
    destroy() {
      alive = false;
      cancelAnimationFrame(raf);
      clearTimeout(quipHideTimer);
    },
  };
}
