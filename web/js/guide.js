// The guide (PROTOCOL.md section 22): a coach that stays with you while you read a report.
// - The port: a floating chat that never leaves you. It knows what is on your screen, what you have read and what
//   you asked before (the hub folds older turns into a summary), so "what does this mean?" just works.
// - Walk me through: a spotlight on the part that matters, an arrow to the exact line, a coach card with why it
//   matters and the questions you are likely to have there (ask them right on the card).
// - Map: the report cut into parts, what to read and what to skim, how long each takes, what you have read.
// - Questions it expects you to have at the part you stopped on, one tap to ask.
// - Select any words on the page: a pill offers to explain them, with the part they come from.
// The page is cut into parts here (the page is what gets marked); the hub plans, predicts and answers (sabha/guide.py).
import { h, icon, clear, setText, autogrow, replace } from './dom.js';
import { post, getToken } from './api.js';
import { renderInto } from './md.js';
import { lotusGlyph } from './lotus.js';

const LS = 'sabha.guide';
const lsGet = () => { try { return JSON.parse(localStorage.getItem(LS) || '{}') || {}; } catch { return {}; } };
const lsSet = (v) => { try { localStorage.setItem(LS, JSON.stringify({ ...lsGet(), ...v })); } catch { /* private mode */ } };
const reduced = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
const narrow = () => innerWidth < 760;
const SVG = 'http://www.w3.org/2000/svg';
const CITE = /\[(c\d{1,3})\]/g;
const typing = (el) => !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const short = (s, n) => { s = String(s || '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s; };
const mins = (w) => Math.max(1, Math.round(w / 220));

// ---------- the page, cut into parts ----------
// A part never crosses a section (h2). Findings, papers, experiments and wave entries are a part each; other blocks
// gather under their h3/h4 until about 240 words.
function chunkPage(body) {
  const out = [];
  let n = 0;
  const push = (sec, head, els) => {
    const text = els.map((e) => e.textContent).join('\n').replace(/\s+/g, ' ').trim();
    if (!text) return;
    const id = 'c' + String(++n).padStart(2, '0');
    for (const e of els) e.dataset.g = id;
    out.push({ id, sec, head, els, text, words: (text.match(/\S+/g) || []).length });
  };
  const walk = (kids, sec) => {
    let cur = [], words = 0, head = '';
    const flush = () => { if (cur.length) push(sec, head, cur); cur = []; words = 0; };
    for (const el of kids) {
      if (el.tagName === 'H2') continue;
      if (/^H[34]$/.test(el.tagName)) { flush(); head = el.textContent.trim(); cur = [el]; continue; }
      const w = (el.textContent.match(/\S+/g) || []).length;
      if (el.matches('.rp-finding, .rp-paper, .rp-exp, .rp-wave, .rp-entry')) {
        flush();
        const hd = el.querySelector('.rp-fhead, h3, h4, summary');
        push(sec, hd ? short(hd.textContent, 140) : head, [el]);
        continue;
      }
      if (words && words + w > 240) flush();
      cur.push(el); words += w;
    }
    flush();
  };
  const loose = Array.from(body.children).filter((el) => !el.matches('section.rp-sec'));
  if (loose.length) walk(loose, 'Introduction');
  for (const sec of body.querySelectorAll(':scope > section.rp-sec')) {
    const h2 = sec.querySelector(':scope > h2');
    walk(Array.from(sec.children), h2 ? h2.textContent.trim() : '');
  }
  return out;
}

const label = (c) => {
  const sec = short(c.sec.replace(/\s*\(.*\)$/, ''), 26);
  return c.head && c.head !== c.sec ? `${sec} › ${short(c.head, 34)}` : sec || c.id;
};

export function createGuide({ root, scroll }) {
  const saved = lsGet();
  const st = {
    sid: '', key: '', meta: {}, chunks: [], by: new Map(), plan: null, imp: new Map(), predicted: {}, read: new Set(),
    dwell: new Map(), now: '', visible: new Set(), tour: null, open: !!saved.open, shown: false, view: 'chat',
    io: null, ticker: 0, predictTimer: 0, scrollTimer: 0, asking: false, model: '', mock: false, turns: 0, opening: null,
  };

  // ---------- the port ----------
  const modelEl = h('span.gd-model.micro');
  const tourBtn = h('button.gd-hbtn', { title: 'Walk me through the parts that matter', onclick: () => startTour(0) }, icon('play', 13), h('span', null, 'Walk me through'));
  const mapBtn = h('button.gd-hbtn', { title: 'The report in parts: what to read, what to skim', onclick: () => setView(st.view === 'map' ? 'chat' : 'map') }, icon('layers', 13), h('span', null, 'Map'));
  const minBtn = h('button.gd-hbtn.icon', { title: 'Fold the guide away (G)', 'aria-label': 'Fold the guide away', onclick: () => setOpen(false) }, icon('down', 15));
  const head = h('div.gd-head', null, h('span.gd-mark', { 'aria-hidden': 'true' }, lotusGlyph(20)), h('b', null, 'Guide'), modelEl,
    h('span.spacer'), tourBtn, mapBtn, minBtn);
  const nowLabel = h('span.gd-now-l.ellipsis', null, '…');
  const meter = h('span.gd-meter.micro');
  const nowEl = h('div.gd-now', null, h('span.gd-eye', { 'aria-hidden': 'true' }), h('span.micro.dim', null, 'on screen'), nowLabel, meter);
  const log = h('div.gd-log', { 'aria-live': 'polite' });
  const mapEl = h('div.gd-map', { hidden: true });
  const sugEl = h('div.gd-sug');
  const ta = h('textarea.gd-input', { rows: 1, placeholder: 'Ask about what you are reading…', 'aria-label': 'Ask the guide',
    onkeydown: (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } } });
  autogrow(ta, 120);
  const sendBtn = h('button.gd-send', { type: 'button', title: 'Ask', 'aria-label': 'Ask', onclick: () => send() }, icon('send', 15));
  const form = h('div.gd-form', null, ta, sendBtn);
  const port = h('aside.gd-port', { role: 'complementary', 'aria-label': 'Guide', hidden: true }, head, nowEl, log, mapEl, sugEl, form);
  const badge = h('span.gd-badge', { hidden: true });
  const orb = h('button.gd-orb', { title: 'Your guide (G)', 'aria-label': 'Open the guide', hidden: true, onclick: () => setOpen(true) }, lotusGlyph(26), badge);
  // a nudge beside the orb on a first visit: the walkthrough is one tap away
  const nudge = h('div.gd-nudge', { hidden: true, role: 'status' },
    h('span.gd-nudge-t', null, h('b', null, 'Your guide is here.'), ' I can walk you through the parts that matter.'),
    h('button.btn.sm.brand', { onclick: () => { nudge.hidden = true; startTour(0); } }, icon('play', 11), 'Walk me through'),
    h('button.gd-x', { 'aria-label': 'Not now', title: 'Not now', onclick: () => { nudge.hidden = true; } }, icon('x', 12)));
  // select words on the page: a pill offers to explain them
  const selBtn = h('button.gd-selask', { hidden: true, onmousedown: (e) => e.preventDefault(), onclick: () => askSel() }, lotusGlyph(15), 'Ask the guide');
  root.append(port, orb, nudge, selBtn);

  // drag the port by its head (wide screens); the place is remembered
  const place = () => {
    const p = lsGet().pos;
    if (!p || narrow()) { port.style.left = port.style.top = ''; return; }
    port.style.left = clamp(p.x, 8, innerWidth - port.offsetWidth - 8) + 'px';
    port.style.top = clamp(p.y, 60, innerHeight - port.offsetHeight - 8) + 'px';
    port.style.right = port.style.bottom = 'auto';
  };
  head.addEventListener('pointerdown', (e) => {
    if (narrow() || e.target.closest('button')) return;
    const r = port.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    head.setPointerCapture(e.pointerId);
    const mv = (ev) => { lsSet({ pos: { x: ev.clientX - dx, y: ev.clientY - dy } }); place(); };
    const up = () => { head.removeEventListener('pointermove', mv); head.removeEventListener('pointerup', up); };
    head.addEventListener('pointermove', mv); head.addEventListener('pointerup', up);
  });
  head.addEventListener('dblclick', () => { lsSet({ pos: null }); place(); });

  function setOpen(on) {
    st.open = on; lsSet({ open: on });
    if (on) nudge.hidden = true;
    paintShell();
    if (on) { place(); requestAnimationFrame(() => { log.scrollTop = log.scrollHeight; if (!narrow()) ta.focus({ preventScroll: true }); }); }
  }
  function paintShell() {
    port.hidden = !st.shown || !st.open;
    orb.hidden = !st.shown || st.open;
  }
  function setView(v) {
    st.view = v;
    mapBtn.classList.toggle('on', v === 'map');
    log.hidden = v === 'map'; mapEl.hidden = v !== 'map'; sugEl.hidden = v === 'map';
    if (v === 'map') paintMap();
  }

  // ---------- what is on screen, what was read ----------
  function readingLine() {
    const r = scroll.getBoundingClientRect();
    const art = scroll.querySelector('.rp-md');
    const ar = art ? art.getBoundingClientRect() : r;
    return { x: ar.left + Math.min(ar.width / 2, 260), y: r.top + r.height * 0.36 };
  }
  function whereAmI() {
    const { x, y } = readingLine();
    let cid = '';
    for (const dy of [0, 24, -24, 60, -60]) {
      // look through the guide's own panels (on a phone the sheet covers the reading line)
      const el = document.elementsFromPoint(x, y + dy).find((e) => e.closest && e.closest('[data-g]'));
      const g = el && el.closest('[data-g]');
      if (g && st.by.has(g.dataset.g)) { cid = g.dataset.g; break; }
    }
    if (!cid && st.visible.size) cid = Array.from(st.visible).sort()[0];
    if (cid && cid !== st.now) {
      st.now = cid;
      const c = st.by.get(cid);
      setText(nowLabel, label(c));
      nowLabel.title = c.head || c.sec;
      clearTimeout(st.predictTimer);
      st.predictTimer = setTimeout(() => suggest(cid), 1100);
      if (st.view === 'map') paintMap();
    }
  }
  const onScroll = () => { if (!st.scrollTimer) st.scrollTimer = setTimeout(() => { st.scrollTimer = 0; whereAmI(); }, 140); };
  scroll.addEventListener('scroll', onScroll, { passive: true });
  function observe() {
    if (st.io) st.io.disconnect();
    st.visible = new Set();
    const seen = new Map();
    st.io = new IntersectionObserver((ents) => {
      for (const en of ents) {
        const id = en.target.dataset.g;
        const n = (seen.get(id) || 0) + (en.isIntersecting ? 1 : -1);
        seen.set(id, Math.max(0, n));
        if (seen.get(id) > 0) st.visible.add(id); else st.visible.delete(id);
      }
    }, { root: scroll });
    for (const c of st.chunks) for (const el of c.els) st.io.observe(el);
  }
  st.ticker = setInterval(() => {
    if (document.hidden || !st.shown || !st.now) return;
    const c = st.by.get(st.now);
    const d = (st.dwell.get(st.now) || 0) + 1;
    st.dwell.set(st.now, d);
    if (c && !st.read.has(st.now) && d >= clamp(Math.round(c.words / 40), 4, 12)) { st.read.add(st.now); paintMeter(); }
  }, 1000);
  function paintMeter() {
    setText(meter, `${st.read.size}/${st.chunks.length} read` + (st.turns ? ` · ${st.turns} asked` : ''));
    meter.title = 'Parts you have spent time on, and questions asked: the guide remembers both for this report';
  }

  // ---------- questions it expects you to have ----------
  async function suggest(cid) {
    if (!st.sid || cid !== st.now) return;
    let qs = st.predicted[cid];
    if (!qs) {
      paintSug(cid, null);
      try {
        const r = await post('/api/guide/predict', { sid: st.sid, chunk: cid, read: Array.from(st.read) });
        qs = st.predicted[cid] = r.questions || [];
      } catch (e) { if (e.status === 404) reopen(); return; }
    }
    if (cid === st.now) paintSug(cid, qs);
  }
  function paintSug(cid, qs) {
    clear(sugEl);
    if (qs === null) { sugEl.append(h('span.gd-sug-l.micro.dim', null, 'thinking what you might ask…')); return; }
    if (!qs || !qs.length) return;
    sugEl.append(h('span.gd-sug-l.micro.dim', null, 'you might ask'), ...qs.map((q) => h('button.gd-chip', { onclick: () => { setOpen(true); ask(q); } }, q)));
    badge.hidden = st.open; setText(badge, String(qs.length));
    orb.classList.toggle('ping', !st.open);
  }

  // ---------- moving through the page ----------
  function unionRect(c) {
    let t = Infinity, l = Infinity, b = -Infinity, r = -Infinity;
    for (const el of c.els) {
      const x = el.getBoundingClientRect();
      if (!x.width && !x.height) continue;
      t = Math.min(t, x.top); l = Math.min(l, x.left); b = Math.max(b, x.bottom); r = Math.max(r, x.right);
    }
    return t === Infinity ? null : { top: t, left: l, bottom: b, right: r, width: r - l, height: b - t };
  }
  function bring(c, anchor) {
    for (const el of c.els) { const d = el.closest('details'); if (d) d.open = true; }
    const sr = scroll.getBoundingClientRect();
    const cr = unionRect(c);
    if (!cr) return;
    const target = anchor ? anchor.getBoundingClientRect() : cr;
    const room = sr.height;
    let y = cr.height < room * 0.6 ? cr.top - sr.top - (room - cr.height) * 0.32 : target.top - sr.top - room * 0.28;
    scroll.scrollTo({ top: scroll.scrollTop + y, behavior: reduced() ? 'auto' : 'smooth' });
  }
  function flash(c) {
    const spot = h('div.gd-spot.flash');
    root.appendChild(spot);
    let n = 0;
    const tick = () => {
      const r = unionRect(c);
      if (r) Object.assign(spot.style, { top: r.top - 8 + 'px', left: r.left - 10 + 'px', width: r.width + 20 + 'px', height: r.height + 16 + 'px' });
      if (++n < 90) requestAnimationFrame(tick);
    };
    tick();
    setTimeout(() => spot.classList.add('out'), 1500);
    setTimeout(() => spot.remove(), 2200);
  }
  function jumpTo(cid) {
    const c = st.by.get(cid);
    if (!c) return;
    if (st.tour) { const i = st.tour.stops.findIndex((s) => s.chunk === cid); if (i >= 0) { goStop(i); return; } }
    bring(c);
    setTimeout(() => flash(c), reduced() ? 0 : 380);
  }

  // The words to look at: found in the part's text (case and spacing ignored) and returned as a Range. The page is
  // never changed: a highlight layer follows the Range's line boxes (wrapping them in <mark> broke the answer's drop
  // cap, whose floated first letter then sat inside the mark).
  function findWords(c, words) {
    const want = String(words || '').toLowerCase().replace(/\s+/g, ' ').trim();
    if (!want) return null;
    const nodes = [];
    for (const el of c.els) {
      const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      while (w.nextNode()) nodes.push(w.currentNode);
    }
    let flat = '';
    const map = [];  // flat index -> [node, offset]
    for (const nd of nodes) {
      const s = nd.data;
      for (let i = 0; i < s.length; i++) {
        const ch = /\s/.test(s[i]) ? ' ' : s[i].toLowerCase();
        if (ch === ' ' && flat.endsWith(' ')) continue;
        flat += ch; map.push([nd, i]);
      }
    }
    let at = flat.indexOf(want), len = want.length;
    if (at < 0) { const pre = want.split(' ').slice(0, 5).join(' '); at = flat.indexOf(pre); len = pre.length; }
    if (at < 0 || !map.length) return null;
    const [n0, o0] = map[at], [n1, o1] = map[Math.min(map.length - 1, at + len - 1)];
    const r = document.createRange();
    try { r.setStart(n0, o0); r.setEnd(n1, o1 + 1); } catch { return null; }
    return r;
  }
  const hls = h('div.gd-hls', { 'aria-hidden': 'true' });
  function paintHl(range) {
    const rects = range ? Array.from(range.getClientRects()).filter((x) => x.width > 1 && x.height < 64) : [];
    while (hls.children.length > rects.length) hls.lastChild.remove();
    while (hls.children.length < rects.length) hls.appendChild(h('i'));
    rects.forEach((x, i) => Object.assign(hls.children[i].style, { left: x.left - 2 + 'px', top: x.top + 1 + 'px', width: x.width + 4 + 'px', height: x.height - 2 + 'px' }));
  }
  function unmark() { clear(hls); }

  // ---------- the walkthrough ----------
  const spot = h('div.gd-spot', { hidden: true });
  const arrow = document.createElementNS(SVG, 'svg');
  arrow.setAttribute('class', 'gd-arrow'); arrow.setAttribute('aria-hidden', 'true');
  arrow.innerHTML = '';
  const defs = document.createElementNS(SVG, 'defs'), mkr = document.createElementNS(SVG, 'marker'), tip = document.createElementNS(SVG, 'path');
  mkr.setAttribute('id', 'gdTip'); mkr.setAttribute('viewBox', '0 0 10 10'); mkr.setAttribute('refX', '7'); mkr.setAttribute('refY', '5');
  mkr.setAttribute('markerWidth', '7'); mkr.setAttribute('markerHeight', '7'); mkr.setAttribute('orient', 'auto-start-reverse');
  tip.setAttribute('d', 'M0 1 L9 5 L0 9 z'); tip.setAttribute('class', 'gd-tip');
  mkr.appendChild(tip); defs.appendChild(mkr); arrow.appendChild(defs);
  const line = document.createElementNS(SVG, 'path');
  line.setAttribute('class', 'gd-line'); line.setAttribute('marker-end', 'url(#gdTip)');
  arrow.appendChild(line);
  arrow.style.display = 'none';
  const card = h('div.gd-card', { hidden: true, role: 'dialog', 'aria-label': 'Walkthrough' });
  root.append(spot, hls, arrow, card);

  async function startTour(from) {
    if (!st.sid) return;
    let plan = st.plan;
    if (!plan || !plan.stops || !plan.stops.length) {
      setOpen(true); setView('chat');
      const note = say('ai', null);
      note.body.append(h('p.gd-thinking', null, h('i'), h('i'), h('i'), ' Planning your walkthrough: picking the parts that matter and the line to look at in each…'));
      try {
        const r = await post('/api/guide/plan', { sid: st.sid });
        plan = st.plan = r.plan;
        for (const p of r.parts || []) st.imp.set(p.id, p.imp);
        note.el.remove();
      } catch (e) { clear(note.body).append(h('p.dim', null, 'Could not plan the walkthrough: ' + e.message)); return; }
    }
    const stops = (plan.stops || []).filter((s) => st.by.has(s.chunk));
    if (!stops.length) return;
    st.tour = { i: 0, stops, intro: plan.intro || '', wasOpen: st.open };
    if (st.open) setOpen(false);  // the card is the guide now; the port comes back when the walkthrough ends
    root.classList.add('gd-touring');
    spot.hidden = false; card.hidden = false; arrow.style.display = '';
    goStop(from || 0);
    loop();
  }
  function endTour() {
    if (!st.tour) return;
    const back = st.tour.wasOpen;
    st.tour = null;
    unmark();
    if (back && st.shown) setOpen(true);
    root.classList.remove('gd-touring');
    spot.hidden = true; card.hidden = true; arrow.style.display = 'none';
    tourBtn.classList.remove('on');
  }
  function goStop(i) {
    const t = st.tour;
    if (!t) return;
    t.i = clamp(i, 0, t.stops.length - 1);
    const stop = t.stops[t.i], c = st.by.get(stop.chunk);
    unmark();
    t.range = findWords(c, stop.mark);
    t.c = c; t.drawn = false;
    st.read.add(c.id); paintMeter();
    bring(c, t.range);
    const ans = h('div.gd-card-ans');
    const dots = h('div.gd-dots', null, t.stops.map((_, j) => h('button.gd-dot' + (j === t.i ? '.on' : j < t.i ? '.done' : ''), { 'aria-label': `Stop ${j + 1}`, onclick: () => goStop(j) })));
    replace(card,  // dom.js append: the native one prints a null child as "null"
      h('div.gd-card-top', null, h('span.gd-step.micro', null, `stop ${t.i + 1} of ${t.stops.length}`), h('span.micro.dim.ellipsis', null, label(c)),
        h('button.gd-x', { title: 'End the walkthrough (Esc)', 'aria-label': 'End the walkthrough', onclick: endTour }, icon('x', 14))),
      t.i === 0 && t.intro ? h('p.gd-intro', null, t.intro) : null,
      h('h3.gd-card-title', null, stop.title),
      stop.why ? (() => { const d = h('div.md.gd-why'); renderInto(d, stop.why); return d; })() : null,
      (stop.ask || []).length ? h('div.gd-card-ask', null, (stop.ask || []).map((q) => h('button.gd-chip', { onclick: () => ask(q, { into: ans }) }, q))) : null,
      ans,
      h('div.gd-card-foot', null, dots, h('span.spacer'),
        h('button.btn.sm.ghost', { disabled: t.i === 0, onclick: () => goStop(t.i - 1) }, 'Back'),
        t.i < t.stops.length - 1 ? h('button.btn.sm.brand', { onclick: () => goStop(t.i + 1) }, 'Next', icon('play', 11))
          : h('button.btn.sm.brand', { onclick: () => { endTour(); setOpen(true); setView('chat'); say('ai', 'That was the walkthrough. Ask me anything about any part: I remember where we went.'); } }, 'Finish')));
    card.classList.remove('in'); void card.offsetWidth; card.classList.add('in');
    line.classList.remove('draw');
  }
  function loop() {
    if (!st.tour) return;
    position();
    requestAnimationFrame(loop);
  }
  function position() {
    const t = st.tour, c = t && t.c;
    if (!c) return;
    const r = unionRect(c);
    if (!r) return;
    const pad = 12;
    Object.assign(spot.style, { top: r.top - pad + 'px', left: r.left - pad - 4 + 'px', width: r.width + pad * 2 + 8 + 'px', height: r.height + pad * 2 + 'px' });
    const W = root.clientWidth, H = root.clientHeight, cw = card.offsetWidth, ch = card.offsetHeight;
    paintHl(t.range);
    const first = t.range ? Array.from(t.range.getClientRects()).find((x) => x.width > 1 && x.height < 64) : null;
    const mk = first || { top: r.top + 10, bottom: r.top + 30, left: r.left, right: r.left + 160 };
    let x, y, side;
    if (narrow()) { side = 'bottom'; x = 8; y = H - ch - 8; }
    else if (r.right + 40 + cw < W - 12) { side = 'right'; x = r.right + 40; y = clamp(mk.top - 46, 70, H - ch - 14); }
    else if (r.left - 40 - cw > 12) { side = 'left'; x = r.left - 40 - cw; y = clamp(mk.top - 46, 70, H - ch - 14); }
    else if (H - Math.min(H, r.bottom) > ch + 30) { side = 'below'; x = clamp(r.left, 12, W - cw - 12); y = Math.min(H, r.bottom) + 20; }
    else { side = 'dock'; x = W - cw - 18; y = H - ch - 18; }
    card.style.left = x + 'px'; card.style.top = y + 'px';
    card.dataset.side = side;
    // the arrow: from the card's edge to the marked line, a soft curve
    const my = (mk.top + mk.bottom) / 2;
    let sx, sy, ex, ey;
    if (side === 'right') { sx = x - 4; sy = clamp(my, y + 24, y + ch - 24); ex = Math.min(mk.right, r.right) + 8; ey = my; }
    else if (side === 'left') { sx = x + cw + 4; sy = clamp(my, y + 24, y + ch - 24); ex = Math.max(mk.left, r.left) - 8; ey = my; }
    else { sx = x + Math.min(cw - 30, Math.max(30, (mk.left + mk.right) / 2 - x)); sy = side === 'below' ? y - 4 : y - 4; ex = (mk.left + mk.right) / 2; ey = side === 'below' ? mk.bottom + 6 : mk.bottom + 6; }
    const visible = !narrow() && ey > 50 && ey < H - 10;  // on a phone the spotlight and the highlight say enough
    line.style.display = visible ? '' : 'none';
    const cx1 = (sx + ex) / 2, cy1 = Math.min(sy, ey) - Math.max(30, Math.abs(ex - sx) * 0.22);
    line.setAttribute('d', `M${sx.toFixed(1)} ${sy.toFixed(1)} Q${cx1.toFixed(1)} ${cy1.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`);
    if (!t.drawn && visible) {
      t.drawn = true;
      const L = line.getTotalLength ? line.getTotalLength() : 300;
      line.style.strokeDasharray = `${L} ${L}`; line.style.strokeDashoffset = reduced() ? '0' : String(L);
      void line.getBoundingClientRect();
      line.classList.add('draw'); line.style.strokeDashoffset = '0';
    }
  }

  // ---------- the map ----------
  function paintMap() {
    if (st.view !== 'map') return;
    const must = st.chunks.filter((c) => (st.imp.get(c.id) || 2) >= 3);
    const mustW = must.reduce((a, c) => a + c.words, 0), allW = st.chunks.reduce((a, c) => a + c.words, 0);
    const secs = [];
    for (const c of st.chunks) { const last = secs[secs.length - 1]; if (last && last.sec === c.sec) last.parts.push(c); else secs.push({ sec: c.sec, parts: [c] }); }
    clear(mapEl).append(
      h('div.gd-map-top', null,
        h('div', null, h('b', null, `${st.chunks.length} parts`), h('span.dim', null, ` · ${must.length} you should not miss (about ${mins(mustW)} min of ${mins(allW)})`)),
        h('button.btn.sm.brand', { onclick: () => startTour(0) }, icon('play', 11), 'Walk me through them')),
      h('div.gd-legend.micro.dim', null, h('i.gd-imp', { 'data-imp': '3' }), 'must read', h('i.gd-imp', { 'data-imp': '2' }), 'worth it', h('i.gd-imp', { 'data-imp': '1' }), 'skim', h('span.gd-ok', null, icon('check', 11)), 'read by you'),
      ...secs.map((s) => h('div.gd-sec', null, h('div.gd-sec-h.micro', null, short(s.sec.replace(/\s*\(.*\)$/, ''), 60) || 'Introduction'),
        s.parts.map((c) => h('button.gd-part' + (c.id === st.now ? '.now' : ''), { onclick: () => jumpTo(c.id), title: c.text.slice(0, 280) },
          h('i.gd-imp', { 'data-imp': String(st.imp.get(c.id) || 2) }),
          h('span.gd-part-t', null, short(c.head && c.head !== c.sec ? c.head : c.text, 92)),
          h('span.gd-part-m.micro.dim', null, `${mins(c.words)}m`),
          st.read.has(c.id) ? h('span.gd-ok', { title: 'You read this' }, icon('check', 11)) : h('span.gd-ok.no'))))));
  }

  // ---------- ask about what you selected ----------
  let sel = null;
  function onSel() {
    const s = document.getSelection();
    const txt = s && !s.isCollapsed ? s.toString().replace(/\s+/g, ' ').trim() : '';
    const node = s && s.anchorNode ? (s.anchorNode.nodeType === 1 ? s.anchorNode : s.anchorNode.parentElement) : null;
    const g = node && node.closest ? node.closest('[data-g]') : null;
    if (!st.shown || st.tour || !txt || txt.length < 3 || txt.length > 700 || !g || !scroll.contains(g) || !st.by.has(g.dataset.g)) { selBtn.hidden = true; sel = null; return; }
    const r = s.getRangeAt(0).getBoundingClientRect();
    sel = { text: txt, chunk: g.dataset.g };
    selBtn.hidden = false;
    selBtn.style.left = clamp(r.left + r.width / 2 - 62, 8, innerWidth - 150) + 'px';
    selBtn.style.top = (r.top > 90 ? r.top - 42 : r.bottom + 10) + 'px';
  }
  function askSel() {
    if (!sel) return;
    const { text, chunk } = sel;
    selBtn.hidden = true; sel = null;
    try { document.getSelection().removeAllRanges(); } catch { /* fine */ }
    setOpen(true);
    ask(text.split(' ').length <= 4 ? `What does "${text}" mean here?` : `Explain this in plain words: "${short(text, 500)}"`, { visible: [chunk] });
  }
  const onUp = () => setTimeout(onSel, 0);
  scroll.addEventListener('mouseup', onUp);
  scroll.addEventListener('keyup', onUp);
  scroll.addEventListener('touchend', () => setTimeout(onSel, 250));
  scroll.addEventListener('scroll', () => { if (!selBtn.hidden) { selBtn.hidden = true; sel = null; } }, { passive: true });

  // ---------- talking ----------
  function say(who, text) {
    const body = h('div.gd-body' + (who === 'ai' ? '.md' : ''));
    if (text != null) { if (who === 'ai') { renderInto(body, text); chips(body); } else body.textContent = text; }
    const el = h('div.gd-msg.' + who, null, body);
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
    return { el, body };
  }
  function chips(el) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, { acceptNode: (n) => (/\[c\d{1,3}\]/.test(n.data) && !n.parentElement.closest('code, pre') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP) });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const n of nodes) {
      const frag = document.createDocumentFragment();
      let last = 0, m;
      const re = new RegExp(CITE.source, 'g');
      while ((m = re.exec(n.data))) {
        if (m.index > last) frag.appendChild(document.createTextNode(n.data.slice(last, m.index)));
        const c = st.by.get(m[1]);
        frag.appendChild(c ? h('button.gd-cite', { type: 'button', title: 'Show me: ' + (c.head || c.sec), onclick: () => jumpTo(c.id) }, short(label(c), 30))
          : document.createTextNode(m[0]));
        last = re.lastIndex;
      }
      if (last < n.data.length) frag.appendChild(document.createTextNode(n.data.slice(last)));
      n.parentNode.replaceChild(frag, n);
    }
  }
  function send() {
    const q = ta.value.trim();
    if (!q) return;
    ta.value = ''; ta.dispatchEvent(new Event('input'));
    ask(q);
  }
  async function ask(q, opt = {}) {
    if (st.asking || !q) return;
    if (!st.sid) { if (st.opening) await st.opening; if (!st.sid) return; }
    st.asking = true; sendBtn.disabled = true;
    if (st.view !== 'chat') setView('chat');
    say('me', q);
    const out = say('ai', null);
    const ctx = h('div.gd-ctx.micro');
    const mdEl = h('div.md');
    const think = h('p.gd-thinking', null, h('i'), h('i'), h('i'));
    out.body.classList.remove('md');
    out.body.append(ctx, mdEl, think);
    let inCard = null;
    if (opt.into) { inCard = { ctx: h('div.gd-ctx.micro'), md: h('div.md'), think: h('p.gd-thinking', null, h('i'), h('i'), h('i')) }; clear(opt.into).append(h('div.gd-q', null, q), inCard.ctx, inCard.md, inCard.think); }
    let acc = '', raf = 0;
    const paint = (final) => {
      raf = 0;
      const text = acc.replace(/^\s*GO\s+c\d+\s*/i, '');
      for (const el of [mdEl, inCard && inCard.md].filter(Boolean)) { renderInto(el, text + (final ? '' : ' ▍')); if (final) chips(el); }
      log.scrollTop = log.scrollHeight;
    };
    const visible = opt.visible || [st.now, ...Array.from(st.visible).filter((x) => x !== st.now)].filter(Boolean).slice(0, 3);
    const body = { sid: st.sid, q, visible, read: Array.from(st.read) };
    try {
      let res = await stream(body);
      if (res.status === 404) { await reopen(); body.sid = st.sid; res = await stream(body); }
      if (!res.ok) throw new Error((await res.text()).slice(0, 200) || 'HTTP ' + res.status);
      const rd = res.body.getReader(), dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await rd.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n')) >= 0) {
          const ln = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
          if (!ln) continue;
          let ev; try { ev = JSON.parse(ln); } catch { continue; }
          if (ev.t === 'ctx') {
            const parts = ev.parts.map((p) => st.by.get(p)).filter(Boolean);
            const txt = `read ${parts.length} part${parts.length === 1 ? '' : 's'}${ev.visible.length ? ', with what is on your screen' : ''}${ev.summary ? ', and what we covered before' : ''}`;
            for (const el of [ctx, inCard && inCard.ctx].filter(Boolean)) { setText(el, txt); el.title = parts.map(label).join('\n'); }
          } else if (ev.t === 'go') {
            const c = st.by.get(ev.chunk);
            if (c) {
              for (const el of [ctx, inCard && inCard.ctx].filter(Boolean)) el.append(h('button.gd-went', { onclick: () => jumpTo(c.id) }, icon('play', 10), 'took you to ' + short(label(c), 40)));
              if (!opt.into) jumpTo(c.id);
            }
          } else if (ev.t === 'text') {
            acc += ev.s;
            if (!raf) raf = requestAnimationFrame(() => paint(false));
          } else if (ev.t === 'error') {
            throw new Error(ev.error);
          } else if (ev.t === 'done') {
            st.turns = ev.turns || st.turns + 1; paintMeter();
          }
        }
      }
      if (raf) cancelAnimationFrame(raf);
      paint(true);
      if (!acc.trim()) renderInto(mdEl, '_The model sent no answer. Try asking again._');
    } catch (e) {
      for (const el of [mdEl, inCard && inCard.md].filter(Boolean)) { clear(el).append(h('p.gd-err', null, 'The guide could not answer: ' + e.message)); }
    } finally {
      think.remove(); if (inCard) inCard.think.remove();
      st.asking = false; sendBtn.disabled = false;
    }
  }
  function stream(body) {
    const tok = getToken();
    return fetch('/api/guide/ask', { method: 'POST', headers: { 'Content-Type': 'application/json', ...(tok ? { Authorization: 'Bearer ' + tok } : {}) }, body: JSON.stringify(body) });
  }

  // ---------- a page arrives ----------
  async function open() {
    const r = await post('/api/guide/open', { key: st.key, title: st.meta.title || '', question: st.meta.question || '',
      chunks: st.chunks.map((c) => ({ id: c.id, sec: c.sec, head: c.head, text: c.text.slice(0, 3000) })) });
    st.sid = r.sid; st.plan = r.plan || null; st.predicted = r.predicted || {}; st.mock = !!r.mock;
    for (const id of r.read || []) st.read.add(id);
    for (const p of r.parts || []) st.imp.set(p.id, p.imp);
    st.model = r.model || '';
    setText(modelEl, r.model ? (r.mock ? 'demo' : short(r.model, 22)) : 'no model yet');
    modelEl.title = r.model ? 'Answers come from ' + r.model + ' on this box' : 'No model is ready on this box yet';
    st.turns = (r.turns || []).length;
    return r;
  }
  async function reopen() { try { await open(); } catch { /* the next ask says why */ } }
  function welcome(r) {
    clear(log);
    const turns = (r && r.turns) || [];
    if (turns.length) {
      log.append(h('div.gd-sep.micro.dim', null, `earlier · ${turns.length} question${turns.length === 1 ? '' : 's'} about this report`));
      for (const t of turns.slice(-8)) { say('me', t.q); say('ai', t.a); }
      log.append(h('div.gd-sep.micro.dim', null, 'now'));
      return;
    }
    const intro = say('ai', null);
    intro.body.append(
      h('p', null, h('b', null, 'I am your guide for this report.'), ' Ask me anything while you read: I see what is on your screen and I remember what we covered.'),
      h('div.gd-starts', null,
        h('button.gd-start', { onclick: () => startTour(0) }, h('span.gd-start-i', null, icon('play', 14)), h('span', null, h('b', null, 'Walk me through it'), h('span.micro.dim', null, 'the parts that matter, one at a time'))),
        h('button.gd-start', { onclick: () => setView('map') }, h('span.gd-start-i', null, icon('layers', 14)), h('span', null, h('b', null, 'Show me the map'), h('span.micro.dim', null, `${st.chunks.length} parts: what to read, what to skim`))),
        h('button.gd-start', { onclick: () => ask('In three sentences, what does this report conclude and how sure is it?') }, h('span.gd-start-i', null, icon('spark', 14)), h('span', null, h('b', null, 'The short version'), h('span.micro.dim', null, 'the conclusion in three sentences')))));
  }

  // key: which report (the memory is kept per report); meta: { title, question }
  async function setPage(body, key, meta = {}) {
    const sameKey = key === st.key;
    endTour();
    st.key = key; st.meta = meta;
    st.chunks = chunkPage(body);
    st.by = new Map(st.chunks.map((c) => [c.id, c]));
    if (!sameKey) { st.read = new Set(); st.dwell = new Map(); st.imp = new Map(); }
    st.now = '';
    st.shown = st.chunks.length > 0;
    paintShell();
    if (!st.shown) return;
    observe();
    paintMeter();
    st.opening = open().catch((e) => { setText(modelEl, 'offline'); modelEl.title = e.message; return null; });
    const r = await st.opening;
    st.opening = null;
    if (!sameKey || !log.childElementCount) welcome(r);
    const seen = lsGet().nudged || {};
    if (r && !st.open && !(r.turns || []).length && !seen[key]) {  // once per report
      lsSet({ nudged: { ...seen, [key]: 1 } });
      nudge.hidden = false;
      setTimeout(() => { nudge.hidden = true; }, 12000);
    }
    paintMeter();
    if (st.view === 'map') paintMap();
    setTimeout(whereAmI, 300);
  }
  function show(on) {
    if (!on) endTour();
    st.shown = on && st.chunks.length > 0;
    paintShell();
  }

  // keys: G opens and folds the guide; in a walkthrough, arrows move and Esc ends it (before the reader sees Esc)
  const onKey = (e) => {
    if (!st.shown) return;
    if (st.tour) {
      if (e.key === 'Escape') { e.stopImmediatePropagation(); e.preventDefault(); endTour(); return; }
      if (typing(document.activeElement)) return;
      if (e.key === 'ArrowRight') { e.preventDefault(); goStop(st.tour.i + 1); return; }
      if (e.key === 'ArrowLeft') { e.preventDefault(); goStop(st.tour.i - 1); return; }
    }
    if (e.key === 'Escape' && st.open && port.contains(document.activeElement)) { e.stopImmediatePropagation(); setOpen(false); return; }
    if ((e.key === 'g' || e.key === 'G') && !e.metaKey && !e.ctrlKey && !e.altKey && !typing(document.activeElement)) { e.preventDefault(); setOpen(!st.open); }
  };
  addEventListener('keydown', onKey, true);
  const onResize = () => { if (st.open) place(); };
  addEventListener('resize', onResize);

  return {
    setPage, show,
    destroy() {
      endTour();
      clearInterval(st.ticker); clearTimeout(st.predictTimer);
      if (st.io) st.io.disconnect();
      scroll.removeEventListener('scroll', onScroll);
      removeEventListener('keydown', onKey, true);
      removeEventListener('resize', onResize);
      port.remove(); orb.remove(); nudge.remove(); selBtn.remove(); spot.remove(); hls.remove(); arrow.remove(); card.remove();
    },
  };
}
