// MakeYourWorkFlow: playful visual multi-agent workflow canvas & live stage.
// Drag agent nodes, pick each agent's loaded model, wire Agent 1 -> Agent 2 with typed comms
// (Full Reply, Goal+Reply, Brief, Critique, JSON, Feedback Loop), press Play, watch packets
// fly live across the wires, and loop in human feedback.

import { h, icon, setText, clear, autogrow, append } from './dom.js';
import { get, post, put, del } from './api.js';
import { getState } from './store.js';
import { renderInto } from './md.js';
import { fmtAgo, truncate } from './format.js';
import { toast } from './notify.js';

const fill = (el, ...kids) => append(clear(el), kids);
const HUES = ['lilac', 'sky', 'mint', 'sun', 'rose', 'coral'];
const ROLE_PRESETS = [
  { role: 'Drafter', hue: 'lilac', kind: 'agent', sys: 'Write a crisp, thorough first draft answering the user task. If feedback arrives, apply every valid improvement.' },
  { role: 'Critic', hue: 'sky', kind: 'judge', sys: 'Audit the draft for flaws, missing edge cases, and fluff. Start with APPROVED if ready; otherwise give 2-3 sharp fixes.' },
  { role: 'Coder', hue: 'mint', kind: 'agent', sys: 'Write clean, production-grade code with brief comments and no filler. Address any review notes carefully.' },
  { role: 'Analyst', hue: 'sun', kind: 'agent', sys: 'Distill facts, numbers, and trade-offs into a sharp structured brief.' },
  { role: 'Judge', hue: 'rose', kind: 'judge', sys: 'Compare all incoming agent answers, resolve contradictions, and write one clear winning final answer.' },
];

const COMM_META = {
  full: { label: 'Full Reply', badge: 'Full', color: '#8B7CF6' },
  prompt_plus: { label: 'Goal + Reply', badge: 'Goal+Reply', color: '#52A9FF' },
  summary: { label: 'Distilled Brief', badge: 'Brief', color: '#3DD68C' },
  critique: { label: 'Critique & Gaps', badge: 'Critique', color: '#FFB224' },
  json: { label: 'Structured JSON', badge: 'JSON', color: '#E58AD0' },
  feedback: { label: 'Feedback Loop', badge: 'Loop', color: '#FF6BB5' },
};

const NODE_W = 278;
const NODE_H = 196;

export function createMakeYourWorkflow(hostEl) {
  let data = { workflows: [], templates: [], comms: [], runs: [] };
  let forge = null;
  let wf = null;       // active editable workflow object
  let run = null;      // active or viewed run
  let loaded = false;
  let selEdgeId = null;
  let wiringFrom = null; // node id when user clicked an output port to wire
  let mouseStage = { x: 0, y: 0 };
  let liveBuf = new Map(); // node_id -> streaming text

  // ---------- top toolbar ----------
  const playSelect = h('select.input.sm.wf-select', { 'aria-label': 'Saved plays and templates' });
  const nameIn = h('input.input.sm.wf-name', { placeholder: 'Workflow name…', 'aria-label': 'Workflow name' });
  const saveBtn = h('button.btn.brand.sm', { onclick: () => saveWf() }, 'Save');
  const starBtn = h('button.btn.sm', { title: 'Publish this play into Fan Favourites', onclick: () => starWf() }, '★ Fav');
  const delBtn = h('button.btn.ghost.sm', { hidden: true, onclick: () => deleteWf() }, icon('trash', 13));
  const starterRow = h('div.wf-starters');

  const toolbar = h('div.wf-toolbar', null,
    h('div.wf-tb-left', null, playSelect, nameIn),
    h('div.wf-tb-right', null,
      h('button.btn.sm', { onclick: () => addNode('agent') }, icon('plus', 13), 'Agent'),
      h('button.btn.sm', { onclick: () => addNode('judge') }, icon('spark', 13), 'Critic / Judge'),
      h('button.btn.sm', { onclick: () => addNode('search') }, icon('search', 13), 'Web Search'),
      h('button.btn.ghost.sm', { title: 'Tidy node layout', onclick: () => autoLayout() }, 'Tidy'),
      starBtn, saveBtn, delBtn));

  // ---------- visual stage ----------
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'wf-svg');
  const nodesLayer = h('div.wf-nodes');
  const edgePop = h('div.wf-edge-pop.card', { hidden: true });
  const wireHint = h('div.wf-wire-hint', { hidden: true });
  const stageInner = h('div.wf-stage-inner', null, svg, nodesLayer, edgePop);
  const stageWrap = h('div.wf-stage', null, stageInner, wireHint);

  // ---------- play dock (bottom) ----------
  const promptIn = h('textarea.input.wf-prompt', { rows: 2, placeholder: 'Give your cast a scene or task to play out… (Enter to play, Shift+Enter for newline)' });
  autogrow(promptIn, 120);
  const playBtn = h('button.btn.brand.wf-play-btn', { onclick: () => runPlay() }, icon('play', 14), 'Play Workflow');
  const stopBtn = h('button.btn.sm.wf-stop-btn', { hidden: true, onclick: () => stopPlay() }, icon('stop', 13), 'Stop');
  const runMeta = h('div.wf-run-meta.mono');
  promptIn.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runPlay(); }
  });

  // ---------- playful feedback bar ----------
  const fbNote = h('input.input.sm.wf-fb-in', { placeholder: 'Whisper feedback to the agents (e.g. "shorter, add concrete code")…' });
  const fbUp = h('button.btn.ghost.sm', { title: 'Love it', onclick: () => sendFeedback('up', false) }, '👍 Great');
  const fbDown = h('button.btn.ghost.sm', { title: 'Needs tweaks', onclick: () => sendFeedback('down', false) }, '👎 Needs tweaks');
  const fbLoop = h('button.btn.brand.sm', { onclick: () => sendFeedback('', true) }, '🔁 Loop with my feedback');
  fbNote.addEventListener('keydown', (e) => { if (e.key === 'Enter') sendFeedback('', true); });
  const fbBar = h('div.wf-fb-bar', { hidden: true },
    h('span.micro', null, 'live feedback'),
    fbUp, fbDown, fbNote, fbLoop);

  const dock = h('div.wf-dock.card', null,
    h('div.wf-dock-row', null, promptIn, playBtn, stopBtn),
    runMeta,
    fbBar);

  // ---------- play script / transcript & recent runs ----------
  const scriptEl = h('div.wf-script');
  const historyEl = h('div.wf-history');

  const wrap = h('div.wf-wrap', null,
    h('div.wf-intro', null,
      h('span.micro', null, 'STARTER PLAYS'),
      starterRow,
      h('span.wf-tip', null, 'Drag nodes · Click a node’s right ● port then another’s left ● port to wire · Click any wire pill to pick comms or loop')),
    toolbar,
    stageWrap,
    dock,
    scriptEl,
    historyEl);
  hostEl.append(wrap);

  nameIn.addEventListener('input', () => { if (wf) wf.name = nameIn.value; });
  playSelect.addEventListener('change', () => {
    const v = playSelect.value;
    if (v === '__new__') { newBlankWf(); return; }
    const found = data.workflows.find((w) => w.id === v) || data.templates.find((t) => t.id === v);
    if (found) loadWf(structuredClone(found), !data.workflows.some((w) => w.id === found.id));
  });

  // Track pointer for live rubber-band wire drawing
  stageInner.addEventListener('pointermove', (e) => {
    if (!wiringFrom) return;
    const rc = stageInner.getBoundingClientRect();
    mouseStage = { x: e.clientX - rc.left, y: e.clientY - rc.top };
    drawEdges();
  });
  stageInner.addEventListener('click', (e) => {
    if (e.target === stageInner || e.target === svg) {
      selEdgeId = null;
      edgePop.hidden = true;
      if (wiringFrom) cancelWire();
      drawEdges();
    }
  });
  addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (wiringFrom) cancelWire();
      if (selEdgeId) { selEdgeId = null; edgePop.hidden = true; drawEdges(); }
    }
  });

  function cancelWire() {
    wiringFrom = null;
    wireHint.hidden = true;
    stageWrap.classList.remove('wiring');
    drawEdges();
  }

  function modelOptions() {
    const opts = [];
    const seen = new Set();
    for (const s of (forge && forge.servers) || []) {
      const label = `${s.role} · ${s.label} [GPU ${(s.gpus || []).join('+')}]`;
      opts.push({ value: s.role, label });
      seen.add(s.role);
    }
    const st = getState();
    for (const m of Object.values((st && st.models) || {})) {
      if (seen.has(m.served_name) || seen.has(m.id)) continue;
      opts.push({ value: m.id, label: m.name || m.served_name || m.id });
      seen.add(m.id);
    }
    if (!opts.length) {
      opts.push({ value: 'deep', label: 'deep (GPU 0)' }, { value: 'reader', label: 'reader (GPU 1)' });
    }
    return opts;
  }

  function newBlankWf() {
    loadWf({
      id: '',
      name: 'My Custom Play',
      blurb: '',
      nodes: [
        { id: 'n1', kind: 'agent', name: 'Agent 1', role: 'Drafter', hue: 'lilac', model: 'deep',
          system: ROLE_PRESETS[0].sys, max_tokens: 800, x: 70, y: 110 },
        { id: 'n2', kind: 'judge', name: 'Agent 2', role: 'Critic', hue: 'sky', model: 'reader',
          system: ROLE_PRESETS[1].sys, max_tokens: 600, x: 450, y: 110 },
      ],
      edges: [
        { id: 'e1', from: 'n1', to: 'n2', comm: 'prompt_plus', note: 'Pass draft + original prompt', max_rounds: 1 },
      ],
    }, true);
  }

  function loadWf(obj, isTemplate = false) {
    wf = structuredClone(obj);
    if (isTemplate) wf._template = true;
    selEdgeId = null;
    edgePop.hidden = true;
    wiringFrom = null;
    run = null;
    liveBuf.clear();
    nameIn.value = wf.name || 'Untitled Play';
    delBtn.hidden = !wf.id || !!wf._template;
    fbBar.hidden = true;
    setText(runMeta, '');
    clear(scriptEl);
    paintSelect();
    paintStage();
  }

  function paintSelect() {
    clear(playSelect);
    if (data.workflows.length) {
      const og = h('optgroup', { label: 'Your saved plays' },
        data.workflows.map((w) => h('option', { value: w.id, selected: wf && !wf._template && wf.id === w.id }, w.name)));
      playSelect.append(og);
    }
    const tg = h('optgroup', { label: 'Starter plays' },
      data.templates.map((t) => h('option', { value: t.id, selected: wf && wf._template && wf.id === t.id }, t.name)));
    playSelect.append(tg, h('option', { value: '__new__' }, '+ New blank play'));

    clear(starterRow);
    for (const t of data.templates) {
      const active = wf && wf.name === t.name;
      starterRow.append(h('button.wf-starter' + (active ? '.on' : ''), {
        title: t.blurb,
        onclick: () => loadWf(t, true),
      }, t.name));
    }
  }

  function addNode(kind) {
    if (!wf) return;
    if (wf.nodes.length >= 10) return toast('Stage full', { body: 'At most 10 nodes per workflow.', tone: 'sun' });
    const n = wf.nodes.length + 1;
    const id = 'n' + Date.now().toString(36).slice(-4);
    const preset = kind === 'judge' ? ROLE_PRESETS[1] : ROLE_PRESETS[(n - 1) % ROLE_PRESETS.length];
    const maxX = wf.nodes.reduce((a, x) => Math.max(a, x.x || 0), 40);
    const node = {
      id,
      kind,
      name: kind === 'search' ? 'Web Scout' : `Agent ${n}`,
      role: kind === 'search' ? 'Search' : (kind === 'judge' ? 'Critic' : preset.role),
      hue: kind === 'search' ? 'mint' : HUES[(n - 1) % HUES.length],
      model: kind === 'search' ? '' : (n % 2 === 1 ? 'deep' : 'reader'),
      system: kind === 'search' ? 'Search the web for fresh sources.' : preset.sys,
      max_tokens: kind === 'judge' ? 600 : 800,
      x: Math.min(maxX + 320, 880),
      y: 60 + ((n - 1) % 3) * 145,
    };
    const prev = wf.nodes[wf.nodes.length - 1];
    wf.nodes.push(node);
    if (prev) {
      wf.edges.push({ id: 'e' + Date.now().toString(36).slice(-4), from: prev.id, to: node.id, comm: 'prompt_plus', note: '', max_rounds: 1 });
    }
    paintStage();
  }

  function autoLayout() {
    if (!wf) return;
    wf.nodes.forEach((n, i) => {
      n.x = 50 + (i % 3) * 345;
      n.y = 55 + Math.floor(i / 3) * 245;
    });
    paintStage();
  }

  // ---------- stage rendering ----------
  function stageSize() {
    const mx = wf.nodes.reduce((a, n) => Math.max(a, (n.x || 0) + NODE_W + 90), 980);
    const my = wf.nodes.reduce((a, n) => Math.max(a, (n.y || 0) + NODE_H + 130), 440);
    return { w: mx, h: my };
  }

  function portOut(n) { return { x: (n.x || 0) + NODE_W, y: (n.y || 0) + 74 }; }
  function portIn(n) { return { x: (n.x || 0), y: (n.y || 0) + 74 }; }

  function edgePath(e) {
    const a = wf.nodes.find((n) => n.id === e.from);
    const b = wf.nodes.find((n) => n.id === e.to);
    if (!a || !b) return null;
    if (e.comm === 'feedback') {
      // Playful sweeping loop arc underneath
      const p1 = { x: (a.x || 0) + NODE_W * 0.5, y: (a.y || 0) + NODE_H - 6 };
      const p2 = { x: (b.x || 0) + NODE_W * 0.5, y: (b.y || 0) + NODE_H - 6 };
      const dip = Math.max(p1.y, p2.y) + 92;
      const d = `M ${p1.x} ${p1.y} C ${p1.x} ${dip}, ${p2.x} ${dip}, ${p2.x} ${p2.y}`;
      return { d, mid: { x: (p1.x + p2.x) / 2, y: dip - 20 }, feedback: true };
    }
    const p1 = portOut(a);
    const p2 = portIn(b);
    const dx = Math.max(Math.abs(p2.x - p1.x) * 0.45, 70);
    const d = `M ${p1.x} ${p1.y} C ${p1.x + dx} ${p1.y}, ${p2.x - dx} ${p2.y}, ${p2.x} ${p2.y}`;
    return { d, mid: { x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2 }, feedback: false };
  }

  function svgEl(tag, attrs = {}) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    return el;
  }

  function drawEdges() {
    if (!wf) return;
    const sz = stageSize();
    stageInner.style.minWidth = sz.w + 'px';
    stageInner.style.minHeight = sz.h + 'px';
    svg.setAttribute('viewBox', `0 0 ${sz.w} ${sz.h}`);
    svg.setAttribute('width', String(sz.w));
    svg.setAttribute('height', String(sz.h));
    svg.innerHTML = '';

    // Defs: arrowheads per comm color
    const defs = svgEl('defs');
    for (const [cid, meta] of Object.entries(COMM_META)) {
      const m = svgEl('marker', { id: `wf-arr-${cid}`, markerWidth: 8, markerHeight: 8, refX: 7, refY: 4, orient: 'auto' });
      m.appendChild(svgEl('path', { d: 'M0,0.8 L7.5,4 L0,7.2 Z', fill: meta.color }));
      defs.appendChild(m);
    }
    svg.appendChild(defs);

    // Draw existing edges + clickable pill overlays
    for (const old of stageInner.querySelectorAll('.wf-pill')) old.remove();

    for (const e of wf.edges) {
      const geom = edgePath(e);
      if (!geom) continue;
      const meta = COMM_META[e.comm] || COMM_META.full;
      const sel = selEdgeId === e.id;
      const g = svgEl('g', { class: 'wf-edge-g' + (sel ? ' sel' : '') + (geom.feedback ? ' fb' : ''), 'data-edge': e.id });
      const hit = svgEl('path', { d: geom.d, fill: 'none', stroke: 'transparent', 'stroke-width': 18, style: 'cursor:pointer' });
      const path = svgEl('path', {
        id: `wf-path-${e.id}`,
        d: geom.d,
        fill: 'none',
        stroke: meta.color,
        'stroke-width': sel ? 3.2 : 2.2,
        'stroke-opacity': sel ? 1 : 0.78,
        'stroke-dasharray': geom.feedback ? '7 5' : '',
        'marker-end': `url(#wf-arr-${e.comm})`,
        class: geom.feedback ? 'wf-path-fb' : 'wf-path',
      });
      hit.addEventListener('click', (ev) => { ev.stopPropagation(); openEdgePop(e, geom.mid); });
      g.append(path, hit);
      svg.appendChild(g);

      const pillTxt = e.comm === 'feedback' ? `🔁 Loop ×${e.max_rounds || 2}` : meta.badge;
      const pill = h('button.wf-pill' + (sel ? '.on' : ''), {
        style: { left: `${geom.mid.x}px`, top: `${geom.mid.y}px`, '--ec': meta.color },
        title: `${meta.label}${e.note ? ' — ' + e.note : ''} (click to edit wire)`,
        onclick: (ev) => { ev.stopPropagation(); openEdgePop(e, geom.mid); },
      }, h('span.wf-pill-dot'), pillTxt);
      stageInner.append(pill);
    }

    // Rubber-band wire while connecting
    if (wiringFrom) {
      const src = wf.nodes.find((n) => n.id === wiringFrom);
      if (src) {
        const p1 = portOut(src);
        const p2 = mouseStage;
        const dx = Math.max(Math.abs(p2.x - p1.x) * 0.45, 60);
        svg.appendChild(svgEl('path', {
          d: `M ${p1.x} ${p1.y} C ${p1.x + dx} ${p1.y}, ${p2.x - dx} ${p2.y}, ${p2.x} ${p2.y}`,
          fill: 'none', stroke: '#E58AD0', 'stroke-width': 2.4, 'stroke-dasharray': '6 4',
        }));
      }
    }
  }

  function animatePacket(edgeId, comm, preview) {
    const pathEl = svg.querySelector(`#wf-path-${CSS.escape(edgeId)}`);
    if (!pathEl || !pathEl.getTotalLength) return;
    const meta = COMM_META[comm] || COMM_META.full;
    const len = pathEl.getTotalLength();
    const orb = h('div.wf-packet', { style: { '--ec': meta.color } },
      h('span.wf-packet-dot'), h('span', null, meta.badge));
    stageInner.append(orb);
    const t0 = performance.now();
    const dur = 950;
    function tick(nowT) {
      const p = Math.min((nowT - t0) / dur, 1);
      const ease = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
      const pt = pathEl.getPointAtLength(len * ease);
      orb.style.left = `${pt.x}px`;
      orb.style.top = `${pt.y}px`;
      orb.style.opacity = p > 0.85 ? String((1 - p) / 0.15) : '1';
      if (p < 1) requestAnimationFrame(tick);
      else orb.remove();
    }
    requestAnimationFrame(tick);
  }

  function openEdgePop(e, mid) {
    selEdgeId = e.id;
    drawEdges();
    const src = wf.nodes.find((n) => n.id === e.from);
    const dst = wf.nodes.find((n) => n.id === e.to);
    const commBtns = Object.entries(COMM_META).map(([cid, meta]) =>
      h('button.wf-comm-opt' + (e.comm === cid ? '.on' : ''), {
        style: { '--ec': meta.color },
        onclick: () => { e.comm = cid; if (cid === 'feedback' && !e.max_rounds) e.max_rounds = 2; openEdgePop(e, mid); drawEdges(); },
      }, h('span.wf-pill-dot'), meta.label));
    const noteIn = h('input.input.sm', {
      value: e.note || '',
      placeholder: 'Optional handoff instruction (e.g. "focus on edge cases")',
      oninput: () => { e.note = noteIn.value; },
    });
    const roundsRow = e.comm === 'feedback'
      ? h('div.wf-ep-row', null,
        h('span.micro', null, 'Max loop rounds'),
        h('div.wf-rounds', null, [1, 2, 3, 4, 5].map((k) =>
          h('button.btn.sm' + ((e.max_rounds || 2) === k ? '.brand' : '.ghost'), {
            onclick: () => { e.max_rounds = k; openEdgePop(e, mid); drawEdges(); },
          }, String(k)))))
      : null;

    fill(edgePop,
      h('div.wf-ep-head', null,
        h('b', null, `${src ? src.name : e.from} → ${dst ? dst.name : e.to}`),
        h('button.btn.ghost.icon.sm', { onclick: () => { selEdgeId = null; edgePop.hidden = true; drawEdges(); } }, icon('x', 14))),
      h('div.micro', null, 'What kind of communication goes across this wire?'),
      h('div.wf-comm-grid', null, commBtns),
      roundsRow,
      noteIn,
      h('div.wf-ep-foot', null,
        h('button.btn.ghost.sm', {
          onclick: () => {
            wf.edges = wf.edges.filter((x) => x.id !== e.id);
            selEdgeId = null;
            edgePop.hidden = true;
            drawEdges();
          },
        }, icon('trash', 13), 'Disconnect wire')));

    edgePop.style.left = `${Math.max(16, Math.min(mid.x - 165, stageSize().w - 350))}px`;
    edgePop.style.top = `${Math.max(16, mid.y + 18)}px`;
    edgePop.hidden = false;
  }

  function paintStage() {
    if (!wf) return;
    clear(nodesLayer);
    const opts = modelOptions();

    for (const node of wf.nodes) {
      const ns = run && run.node_state && run.node_state[node.id];
      const st = (ns && ns.status) || 'idle';
      const streamTxt = liveBuf.get(node.id) || (ns && ns.output) || '';

      const nameEd = h('input.wf-n-name', {
        value: node.name,
        'aria-label': 'Agent name',
        oninput: () => { node.name = nameEd.value; },
      });
      const roleEd = h('input.wf-n-role', {
        value: node.role,
        'aria-label': 'Role',
        oninput: () => { node.role = roleEd.value; },
      });

      const modelSel = node.kind === 'search'
        ? h('div.wf-n-model.mono', null, '🌐 Key-free Web Search')
        : h('select.wf-n-model', {
          'aria-label': 'Model for ' + node.name,
          onchange: (ev) => { node.model = ev.target.value; },
        }, opts.map((o) => h('option', { value: o.value, selected: node.model === o.value }, o.label)));
      if (node.kind !== 'search' && node.model && !opts.some((o) => o.value === node.model)) {
        modelSel.append(h('option', { value: node.model, selected: true }, node.model));
      }

      const sysTa = h('textarea.wf-n-sys', {
        rows: 2,
        placeholder: 'What should this agent do?',
        oninput: () => { node.system = sysTa.value; },
      }, node.system || '');

      const presetBar = node.kind === 'search' ? null : h('div.wf-n-presets', null,
        ROLE_PRESETS.map((p) => h('button.wf-pchip', {
          type: 'button',
          onclick: () => {
            node.role = p.role;
            node.hue = p.hue;
            node.kind = p.kind;
            node.system = p.sys;
            paintStage();
          },
        }, p.role)));

      const statusBadge = st === 'running'
        ? h('span.wf-st.live', null, `speaking · R${ns.round || 1}`)
        : st === 'done'
          ? h('span.wf-st.done', null, `${ns.tokens_out || 0} tok · ${((ns.ms || 0) / 1000).toFixed(1)}s`)
          : st === 'failed'
            ? h('span.wf-st.bad', null, 'error')
            : h('span.wf-st', null, node.kind);

      const bubble = streamTxt
        ? h('div.wf-bubble' + (st === 'running' ? '.live' : ''), null,
          h('div.wf-bubble-txt', null, truncate(streamTxt, 240)))
        : null;

      // Input & output ports for visual wiring
      const inPort = h('button.wf-port.in', {
        type: 'button',
        title: 'Connect incoming wire here',
        onclick: (ev) => {
          ev.stopPropagation();
          if (!wiringFrom) return;
          if (wiringFrom === node.id) { cancelWire(); return; }
          const exists = wf.edges.some((e) => e.from === wiringFrom && e.to === node.id);
          if (!exists) {
            // If target is to the left of source, default to playful Feedback Loop!
            const srcNode = wf.nodes.find((x) => x.id === wiringFrom);
            const isBack = srcNode && (node.x || 0) < (srcNode.x || 0);
            const newE = {
              id: 'e' + Date.now().toString(36).slice(-4),
              from: wiringFrom,
              to: node.id,
              comm: isBack ? 'feedback' : 'prompt_plus',
              note: '',
              max_rounds: isBack ? 2 : 1,
            };
            wf.edges.push(newE);
            cancelWire();
            const g = edgePath(newE);
            if (g) openEdgePop(newE, g.mid);
            toast(isBack ? 'Feedback loop wired!' : 'Agents wired!', { body: 'Click the wire pill anytime to change comms style.', tone: 'mint', timeout: 3000 });
          } else {
            cancelWire();
          }
        },
      });
      const outPort = h('button.wf-port.out', {
        type: 'button',
        title: 'Wire from this agent to another agent',
        onclick: (ev) => {
          ev.stopPropagation();
          wiringFrom = node.id;
          const p = portOut(node);
          mouseStage = { x: p.x + 50, y: p.y };
          stageWrap.classList.add('wiring');
          setText(wireHint, `Wiring from ${node.name} — click another agent's left ● port (Esc to cancel)`);
          wireHint.hidden = false;
          drawEdges();
        },
      });

      const headEl = h('div.wf-n-head', null,
        h('span.wf-n-orb'),
        h('div.wf-n-titles', null, nameEd, roleEd),
        statusBadge,
        wf.nodes.length > 1 ? h('button.btn.ghost.icon.sm.wf-n-del', {
          title: 'Remove agent',
          onclick: (ev) => {
            ev.stopPropagation();
            wf.nodes = wf.nodes.filter((x) => x.id !== node.id);
            wf.edges = wf.edges.filter((e) => e.from !== node.id && e.to !== node.id);
            paintStage();
          },
        }, icon('x', 13)) : null);

      const card = h('div.wf-node.card', {
        class: `hue-${node.hue || 'lilac'} st-${st}`,
        'data-node': node.id,
        style: { left: `${node.x || 0}px`, top: `${node.y || 0}px`, width: `${NODE_W}px` },
      }, inPort, outPort, headEl, modelSel, sysTa, presetBar, bubble);

      // Drag node by its header
      headEl.addEventListener('pointerdown', (ev) => {
        if (ev.target.closest('input, button, select')) return;
        ev.preventDefault();
        const startX = ev.clientX, startY = ev.clientY;
        const ox = node.x || 0, oy = node.y || 0;
        card.classList.add('dragging');
        const onMove = (m) => {
          node.x = Math.max(16, Math.round(ox + m.clientX - startX));
          node.y = Math.max(16, Math.round(oy + m.clientY - startY));
          card.style.left = node.x + 'px';
          card.style.top = node.y + 'px';
          drawEdges();
        };
        const onUp = () => {
          card.classList.remove('dragging');
          removeEventListener('pointermove', onMove);
          removeEventListener('pointerup', onUp);
        };
        addEventListener('pointermove', onMove);
        addEventListener('pointerup', onUp);
      });

      nodesLayer.append(card);
    }
    drawEdges();
  }

  function paintLiveNode(nodeId) {
    const card = nodesLayer.querySelector(`[data-node="${CSS.escape(nodeId)}"]`);
    if (!card || !run) return;
    const ns = run.node_state && run.node_state[nodeId];
    if (!ns) return;
    const st = ns.status || 'waiting';
    card.className = `wf-node card hue-${ns.hue || 'lilac'} st-${st}`;
    let bub = card.querySelector('.wf-bubble');
    const txt = liveBuf.get(nodeId) || ns.output || '';
    if (txt) {
      if (!bub) {
        bub = h('div.wf-bubble', null, h('div.wf-bubble-txt'));
        card.append(bub);
      }
      bub.classList.toggle('live', st === 'running');
      setText(bub.firstChild, truncate(txt, 240));
    }
    const badge = card.querySelector('.wf-st');
    if (badge) {
      badge.className = 'wf-st' + (st === 'running' ? ' live' : st === 'done' ? ' done' : st === 'failed' ? ' bad' : '');
      setText(badge, st === 'running' ? `speaking · R${ns.round || 1}` : st === 'done' ? `${ns.tokens_out || 0} tok · ${((ns.ms || 0) / 1000).toFixed(1)}s` : st);
    }
  }

  function paintScript() {
    clear(scriptEl);
    if (!run) return;
    const items = run.transcript || [];
    if (!items.length && run.status === 'running') {
      scriptEl.append(h('div.wf-script-head', null, h('span.micro', null, 'LIVE PLAY SCRIPT'), h('span.mono', null, 'curtain rising…')));
      return;
    }
    if (!items.length) return;
    scriptEl.append(h('div.wf-script-head', null,
      h('span.micro', null, `PLAY SCRIPT · ${items.length} TURN${items.length === 1 ? '' : 'S'} · ${run.rounds || 1} ROUND${(run.rounds || 1) === 1 ? '' : 'S'}`),
      h('span.mono', null, run.status === 'done' ? `finished in ${((run.ms || 0) / 1000).toFixed(1)}s` : run.status)));
    const list = h('div.wf-turns');
    for (const t of items) {
      const body = h('div.wf-turn-body.md');
      renderInto(body, t.output || '');
      list.append(h('div.wf-turn.card', { class: `hue-${t.hue || 'lilac'}` },
        h('div.wf-turn-h', null,
          h('span.wf-n-orb'),
          h('b', null, `${t.name}`),
          h('span.nm-chip', null, t.role),
          h('span.nm-chip', null, `Round ${t.round}`),
          t.model ? h('span.mono.wf-turn-m', null, t.model) : null,
          t.approved === true ? h('span.wf-badge-ok', null, '✓ APPROVED') : null,
          h('span.mono.wf-turn-t', null, `${t.tokens_out || 0} tok · ${((t.ms || 0) / 1000).toFixed(1)}s`)),
        body));
    }
    scriptEl.append(list);
  }

  function paintHistory() {
    clear(historyEl);
    const runs = data.runs || [];
    if (!runs.length) return;
    historyEl.append(h('div.micro.wf-hist-h', null, 'Recent plays'),
      h('div.wf-hist-list', null, runs.slice(0, 8).map((r) =>
        h('button.wf-hist-row' + (run && run.id === r.id ? '.on' : ''), {
          onclick: async () => {
            try {
              const full = await get(`/api/nirmana/workflows/runs/${r.id}`);
              run = full;
              if (full.workflow) { wf = structuredClone(full.workflow); nameIn.value = wf.name; }
              liveBuf.clear();
              paintStage();
              paintRunState();
            } catch (e) { toast('Could not load run', { body: e.message, tone: 'bad' }); }
          },
        },
        h('span.nm-dot', { class: `st-${r.status}` }),
        h('b', null, r.workflow_name || 'Play'),
        h('span.wf-hist-in', null, truncate(r.input || '', 70)),
        h('span.mono', null, `${r.rounds || 1}R · ${fmtAgo(r.created_ts)}`)))));
  }

  function paintRunState() {
    if (!run) {
      playBtn.hidden = false; stopBtn.hidden = true; fbBar.hidden = true;
      return;
    }
    const running = run.status === 'running';
    playBtn.hidden = running;
    stopBtn.hidden = !running;
    fbBar.hidden = running;
    setText(runMeta, running
      ? `Playing "${run.workflow_name}" · Round ${run.rounds || 1}…`
      : run.status === 'done'
        ? `Done in ${((run.ms || 0) / 1000).toFixed(1)}s across ${run.rounds || 1} round${(run.rounds || 1) === 1 ? '' : 's'}${run.human_feedback ? ' (with your feedback)' : ''}`
        : `${run.status}: ${run.error || ''}`);
    paintScript();
  }

  // ---------- actions ----------
  async function starWf() {
    if (!wf) return;
    wf.name = nameIn.value.trim() || 'Untitled Play';
    starBtn.disabled = true;
    try {
      await post('/api/nirmana/favorites', {
        ...wf,
        kind: 'play',
        category: 'Custom',
        badge: 'Your Fav',
        sample_prompt: promptIn.value.trim(),
      });
      toast('Added to Fan Favourites!', { body: `"${wf.name}" is now in Fan Favourites & Talk's Nirmana Plays.`, tone: 'mint' });
    } catch (e) {
      toast('Could not favourite', { body: e.message, tone: 'bad' });
    } finally { starBtn.disabled = false; }
  }

  async function saveWf() {
    if (!wf) return;
    wf.name = nameIn.value.trim() || 'Untitled Play';
    saveBtn.disabled = true;
    try {
      const saved = wf.id && !wf._template
        ? await put(`/api/nirmana/workflows/${wf.id}`, wf)
        : await post('/api/nirmana/workflows', wf);
      wf = structuredClone(saved);
      delete wf._template;
      delBtn.hidden = false;
      toast('Workflow saved', { body: `"${wf.name}" is stored on the box and ready anytime.`, tone: 'mint' });
      await refresh();
    } catch (e) {
      toast('Could not save', { body: e.message, tone: 'bad' });
    } finally { saveBtn.disabled = false; }
  }

  async function deleteWf() {
    if (!wf || !wf.id || wf._template) return;
    if (!confirm(`Delete saved workflow "${wf.name}"?`)) return;
    try {
      await del(`/api/nirmana/workflows/${wf.id}`);
      toast('Deleted', { body: wf.name });
      wf = null;
      await refresh();
    } catch (e) { toast('Could not delete', { body: e.message, tone: 'bad' }); }
  }

  async function runPlay() {
    if (!wf) return;
    const text = promptIn.value.trim();
    if (!text) { promptIn.focus(); return toast('Give the cast a prompt', { body: 'Type a task or question below to start the play.', tone: 'sun' }); }
    playBtn.disabled = true;
    liveBuf.clear();
    try {
      run = await post('/api/nirmana/workflows/runs', { workflow: wf, input: text });
      paintStage();
      paintRunState();
    } catch (e) {
      toast('Could not start play', { body: e.message, tone: 'bad' });
    } finally { playBtn.disabled = false; }
  }

  async function stopPlay() {
    if (!run) return;
    try { await post(`/api/nirmana/workflows/runs/${run.id}/stop`); } catch (e) { toast('Stop failed', { body: e.message, tone: 'bad' }); }
  }

  async function sendFeedback(rating, rerun) {
    if (!run) return;
    const note = fbNote.value.trim();
    if (rerun && !note && !rating) {
      fbNote.focus();
      return toast('Add a quick note', { body: 'Tell the agents what to adjust, then loop!', tone: 'sun' });
    }
    fbLoop.disabled = true;
    try {
      const res = await post(`/api/nirmana/workflows/runs/${run.id}/feedback`, { rating, note, rerun });
      if (res.rerun) {
        run = res.rerun;
        liveBuf.clear();
        fbNote.value = '';
        paintStage();
        paintRunState();
        toast('Looping with your feedback!', { body: 'The agents are running a fresh round with your note.', tone: 'mint' });
      } else {
        toast('Feedback saved', { body: rating === 'up' ? 'Marked great 👍' : 'Noted — add a tweak and click Loop!', tone: 'mint' });
      }
    } catch (e) {
      toast('Feedback failed', { body: e.message, tone: 'bad' });
    } finally { fbLoop.disabled = false; }
  }

  async function refresh() {
    try { data = await get('/api/nirmana/workflows'); } catch (e) { return; }
    loaded = true;
    if (!wf) {
      const first = data.workflows[0] || data.templates[0];
      if (first) loadWf(first, !data.workflows.length);
      else newBlankWf();
    } else {
      paintSelect();
    }
    paintHistory();
  }

  return {
    show() { if (!loaded) refresh(); else paintStage(); },
    loadPlay(playObj, autoRun = false) {
      loadWf(playObj, true);
      if (playObj.sample_prompt) { promptIn.value = playObj.sample_prompt; }
      if (autoRun && promptIn.value.trim()) {
        setTimeout(() => runPlay(), 120);
      } else {
        requestAnimationFrame(() => promptIn.focus());
      }
    },
    models(f) { forge = f; if (loaded && wf) paintStage(); },
    event(ev) {
      const d = ev.data || {};
      if (ev.type === 'nirmana.wf.run' && d.run) {
        if (run && run.id === d.run.id) {
          run = d.run;
          for (const nid of Object.keys(run.node_state || {})) paintLiveNode(nid);
          paintRunState();
          if (run.status !== 'running') refresh();
        }
      } else if (ev.type === 'nirmana.wf.delta' && run && d.run_id === run.id && d.text) {
        const cur = (liveBuf.get(d.node_id) || '') + d.text;
        liveBuf.set(d.node_id, cur);
        paintLiveNode(d.node_id);
      } else if (ev.type === 'nirmana.wf.packet' && run && d.run_id === run.id) {
        animatePacket(d.edge_id, d.comm, d.preview);
      }
    },
  };
}
