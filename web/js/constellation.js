// SeeEverything: Obsidian-style 60fps Infinite Canvas + 4-Tier Semantic Zoom Constellation.
// Scales from 10 blocks to 1,000,000+ LOC:
//   Altitude 1 (Galaxy, zoom < 0.55)       -> Multi-Block nebula planets + bundled inter-MB highways
//   Altitude 2 (Constellation, 0.55..1.35) -> Obsidian force-clustered functional bracket stars + live drag physics
//   Altitude 3 (Solar, 1.35..2.35)         -> Nested sub-block moons orbiting parent blocks + rich metadata
//   Altitude 4 (Code Lens, zoom >= 2.35)   -> Live inline code lines rendered right inside focused block cards
// Zero hover popups covering the graph: click locks into a clean side Inspector Dock; double-click opens code cell.

import { h, icon, clear } from './dom.js';

const HUE_HEX = {
  sky: '#52A9FF',
  mint: '#3DD68C',
  lilac: '#A78BFA',
  sun: '#FFB224',
  rose: '#FF6BB5',
  coral: '#FF6369',
};
const hexOf = (hue) => HUE_HEX[hue] || HUE_HEX.sky;

function hexRgba(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

export function createConstellation({ art, search = '', onJumpBlock, onJumpCell }) {
  const blocks = art.blocks || [];
  const doc = art.doc || { cells: [] };
  const cellsByIdx = new Map((doc.cells || []).map((c) => [c.index, c]));
  const blockById = new Map(blocks.map((b) => [b.id, b]));
  const allRels = art.relations || [];

  // Build Multi-Block groups (fallback to cell groups while Pass 1 is still running)
  let rawMbs = art.multiblocks || [];
  if (!rawMbs.length && blocks.length) {
    const byCell = new Map();
    for (const b of blocks) {
      if (!byCell.has(b.cell_index)) byCell.set(b.cell_index, []);
      byCell.get(b.cell_index).push(b);
    }
    rawMbs = Array.from(byCell.entries()).map(([ci, list], i) => ({
      id: `C${String(ci).padStart(2, '0')}`,
      title: (cellsByIdx.get(ci) && cellsByIdx.get(ci).title) || list[0].cell_label || `Cell ${ci}`,
      core_purpose: 'Pass 1 brackets (Multi-Blocks synthesize in Pass 2)',
      key_outcomes: '',
      hue: list[0].hue || Object.keys(HUE_HEX)[i % 6],
      block_ids: list.map((x) => x.id),
      start_line: list[0].start_line,
      end_line: list[list.length - 1].end_line,
    }));
  }

  // Relation kind counts
  const kindCounts = new Map();
  for (const r of allRels) kindCounts.set(r.kind, (kindCounts.get(r.kind) || 0) + 1);

  let activeKind = 'all';
  let hopDepth = 1; // 1 | 2
  let query = (search || '').trim().toLowerCase();
  let selectedId = null; // block id or 'MB:...'
  let hoveredId = null;
  let dragging = null;   // node being dragged
  let panning = null;    // { sx, sy, cx, cy }
  let movedDrag = false;
  let cam = { x: 0, y: 0, z: 0.92 };
  let targetCam = null;  // { x, y, z } smooth fly-to animation
  let destroyed = false;
  let rafId = 0;
  let clock = 0;

  // ---------- Build Graph Data & Force Layout ----------
  const mbNodes = [];
  const mbById = new Map();
  const nodes = [];
  const nodeById = new Map();
  const subNodes = [];

  // Place Multi-Blocks in a spacious golden-angle / ring layout scaled to cluster sizes
  const nMb = Math.max(1, rawMbs.length);
  const ringR = nMb === 1 ? 0 : Math.max(250, 175 * Math.sqrt(nMb) + 95);
  rawMbs.forEach((mb, i) => {
    const kids = (mb.block_ids || []).map((id) => blockById.get(id)).filter(Boolean);
    const loc = kids.reduce((s, b) => s + Math.max(1, (b.end_line || 0) - (b.start_line || 0) + 1), 0);
    const angle = (i / nMb) * Math.PI * 2 - Math.PI / 2;
    const spread = nMb > 8 ? ringR * (0.65 + 0.45 * ((i % 2) ? 1 : 0.6)) : ringR;
    const cx = Math.cos(angle) * spread;
    const cy = Math.sin(angle) * spread * 0.78;
    const clusterR = Math.max(108, 48 + Math.sqrt(Math.max(1, kids.length)) * 52);
    const m = {
      id: mb.id,
      raw: mb,
      x: cx,
      y: cy,
      r: clusterR,
      loc,
      hue: mb.hue || 'sky',
      color: hexOf(mb.hue),
      blockIds: kids.map((k) => k.id),
    };
    mbNodes.push(m);
    mbById.set(mb.id, m);

    // Seed child blocks in phyllotaxis spiral inside their Multi-Block cluster
    const golden = 2.399963229728653;
    kids.forEach((b, j) => {
      const bLoc = Math.max(1, (b.end_line || 0) - (b.start_line || 0) + 1);
      const frac = kids.length === 1 ? 0 : Math.sqrt((j + 0.6) / kids.length);
      const rad = frac * (clusterR - 30);
      const th = j * golden + i * 1.1;
      const deg = allRels.filter((r) => r.from === b.id || r.to === b.id).length;
      const nr = Math.min(26, Math.max(9.5, 8.5 + Math.log2(bLoc + 1) * 1.9 + Math.min(6, deg * 0.85)));
      const n = {
        id: b.id,
        raw: b,
        mbId: mb.id,
        x: cx + Math.cos(th) * rad,
        y: cy + Math.sin(th) * rad,
        vx: 0,
        vy: 0,
        r: nr,
        loc: bLoc,
        deg,
        hue: b.hue || mb.hue || 'sky',
        color: hexOf(b.hue || mb.hue),
      };
      nodes.push(n);
      nodeById.set(b.id, n);

      // Sub-block moons
      const subs = b.sub_blocks || [];
      subs.forEach((sb, sj) => {
        const st = (sj / Math.max(1, subs.length)) * Math.PI * 2 - Math.PI / 3;
        subNodes.push({
          id: sb.id || `${b.id}.${sj + 1}`,
          parentId: b.id,
          raw: sb,
          angle: st,
          orbit: nr + 24,
          color: n.color,
        });
      });
    });
  });

  // Pre-compute bundled Multi-Block <-> Multi-Block highways for Galaxy altitude
  function buildMbEdges(rels) {
    const map = new Map();
    for (const r of rels) {
      const fn = nodeById.get(r.from);
      const tn = nodeById.get(r.to);
      if (!fn || !tn || fn.mbId === tn.mbId) continue;
      const key = `${fn.mbId}->${tn.mbId}`;
      if (!map.has(key)) map.set(key, { from: fn.mbId, to: tn.mbId, count: 0, kinds: new Set(), items: [] });
      const e = map.get(key);
      e.count++;
      e.kinds.add(r.kind);
      e.items.push(r);
    }
    return Array.from(map.values());
  }

  // Fast deterministic Obsidian physics step (settles cleanly in ~90 ticks, then live during drag)
  let simEnergy = 1;
  function stepPhysics(iters = 1) {
    const N = nodes.length;
    if (!N) return;
    for (let it = 0; it < iters; it++) {
      // 1) Gentle cluster gravity toward parent Multi-Block anchor
      for (let i = 0; i < N; i++) {
        const a = nodes[i];
        if (a === dragging) continue;
        const mb = mbById.get(a.mbId);
        if (mb) {
          a.vx += (mb.x - a.x) * 0.022;
          a.vy += (mb.y - a.y) * 0.022;
        }
      }
      // 2) Node-node repulsion (exact for <= 300 nodes, intra-cluster + sampled for huge graphs)
      const stride = N > 300 ? Math.ceil(N / 220) : 1;
      for (let i = 0; i < N; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < N; j += stride) {
          const b = nodes[j];
          const dx = b.x - a.x || 0.01;
          const dy = b.y - a.y || 0.01;
          const d2 = dx * dx + dy * dy;
          const minSep = (a.r + b.r) * (a.mbId === b.mbId ? 3.2 : 4.4);
          if (d2 < minSep * minSep) {
            const d = Math.sqrt(d2) || 1;
            const f = ((minSep - d) / d) * 0.28;
            if (a !== dragging) { a.vx -= dx * f; a.vy -= dy * f; }
            if (b !== dragging) { b.vx += dx * f; b.vy += dy * f; }
          }
        }
      }
      // 3) Relation spring pull (gentle pull so connected blocks gravitate cleanly)
      for (const r of allRels) {
        const a = nodeById.get(r.from);
        const b = nodeById.get(r.to);
        if (!a || !b) continue;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const d = Math.hypot(dx, dy) || 1;
        const ideal = a.mbId === b.mbId ? 76 : 230;
        const k = a.mbId === b.mbId ? 0.014 : 0.0024;
        const pull = (d - ideal) * k;
        const fx = (dx / d) * pull;
        const fy = (dy / d) * pull;
        if (a !== dragging) { a.vx += fx; a.vy += fy; }
        if (b !== dragging) { b.vx -= fx; b.vy -= fy; }
      }
      // 4) Integrate + damp
      let totalV = 0;
      for (let i = 0; i < N; i++) {
        const a = nodes[i];
        if (a === dragging) { a.vx = 0; a.vy = 0; continue; }
        a.vx *= 0.78;
        a.vy *= 0.78;
        a.x += Math.max(-18, Math.min(18, a.vx));
        a.y += Math.max(-18, Math.min(18, a.vy));
        totalV += Math.abs(a.vx) + Math.abs(a.vy);
      }
      // Re-fit each Multi-Block's aura center/radius softly around its children
      for (const mb of mbNodes) {
        const kids = mb.blockIds.map((id) => nodeById.get(id)).filter(Boolean);
        if (!kids.length) continue;
        let sx = 0, sy = 0;
        for (const k of kids) { sx += k.x; sy += k.y; }
        const mx = sx / kids.length, my = sy / kids.length;
        mb.cx = mx; mb.cy = my;
        let maxD = 54;
        for (const k of kids) maxD = Math.max(maxD, Math.hypot(k.x - mx, k.y - my) + k.r + 28);
        mb.auraR = maxD;
      }
      simEnergy = totalV / Math.max(1, N);
    }
  }
  stepPhysics(85);

  // ---------- DOM Shell ----------
  const wrap = h('div.cx-ob-wrap');

  // Top Controls Bar
  const filterGroup = h('div.cx-se-filters');
  const altitudePill = h('span.cx-ob-alt', null, 'CONSTELLATION · Brackets');
  const hopBtn = h('button.cx-se-pill', {
    title: 'Causal ripple depth when a node is selected',
    onclick: () => { hopDepth = hopDepth === 1 ? 2 : 1; hopBtn.textContent = `${hopDepth}-hop ripple`; },
  }, '1-hop ripple');

  function setAltitude(z) {
    targetCam = { x: cam.x, y: cam.y, z };
  }
  function fitCamera(instant = false) {
    if (!nodes.length) return;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const mb of mbNodes) {
      const mx = mb.cx ?? mb.x, my = mb.cy ?? mb.y, r = mb.auraR || mb.r;
      minX = Math.min(minX, mx - r); maxX = Math.max(maxX, mx + r);
      minY = Math.min(minY, my - r); maxY = Math.max(maxY, my + r);
    }
    const bw = Math.max(320, maxX - minX + 100);
    const bh = Math.max(320, maxY - minY + 100);
    const rect = canvasWrap.getBoundingClientRect();
    const cw = Math.max(320, rect.width || 900);
    const ch = Math.max(320, rect.height || 540);
    const z = Math.max(0.24, Math.min(1.25, Math.min(cw / bw, ch / bh) * 0.92));
    const tx = (minX + maxX) / 2;
    const ty = (minY + maxY) / 2;
    if (instant) cam = { x: tx, y: ty, z };
    else targetCam = { x: tx, y: ty, z };
  }

  function flyToNode(id, zoomMin = 1.15) {
    const n = nodeById.get(id);
    if (n) {
      targetCam = { x: n.x, y: n.y, z: Math.max(cam.z, zoomMin) };
      selectEntity(id);
      return;
    }
    const mb = mbById.get(id);
    if (mb) {
      targetCam = { x: mb.cx ?? mb.x, y: mb.cy ?? mb.y, z: 0.9 };
      selectEntity('MB:' + id);
    }
  }

  function renderFilterPills() {
    clear(filterGroup);
    filterGroup.appendChild(h('button', {
      class: 'cx-se-pill' + (activeKind === 'all' ? ' on' : ''),
      onclick: () => { activeKind = 'all'; renderFilterPills(); },
    }, `All (${allRels.length})`));
    for (const [k, cnt] of kindCounts.entries()) {
      filterGroup.appendChild(h('button', {
        class: 'cx-se-pill' + (activeKind === k ? ' on' : ''),
        onclick: () => { activeKind = k; renderFilterPills(); },
      }, `${k} (${cnt})`));
    }
  }
  renderFilterPills();

  const topBar = h('div.cx-se-bar', null,
    filterGroup,
    h('div.cx-se-filters', null,
      altitudePill,
      hopBtn,
      h('button.cx-se-pill', { title: 'Galaxy zoom (Multi-Blocks)', onclick: () => setAltitude(0.42) }, 'Galaxy'),
      h('button.cx-se-pill', { title: 'Constellation zoom (Brackets)', onclick: () => setAltitude(0.95) }, 'Nodes'),
      h('button.cx-se-pill', { title: 'Solar zoom (Sub-Blocks)', onclick: () => setAltitude(1.75) }, 'Sub-Blocks'),
      h('button.cx-se-pill', { title: 'Code Lens zoom (Inline LOC)', onclick: () => setAltitude(2.65) }, 'Code Lens'),
      h('button.cx-se-pill', { title: 'Fit entire universe', onclick: () => fitCamera(false) }, 'Fit')));

  // Canvas Stage + HUD + Minimap + Side Inspector Dock
  const canvas = h('canvas.cx-ob-canvas');
  const hudLine = h('div.cx-ob-hud', null, 'Drag to pan · Scroll to semantic-zoom (Galaxy → Nodes → Sub-Blocks → Code Lens) · Drag any node · Click to inspect · Double-click to open code');
  const miniCanvas = h('canvas.cx-ob-mini', { width: 154, height: 106, title: 'Galaxy Radar — click to fly' });
  const canvasWrap = h('div.cx-ob-stage', null, canvas, hudLine, miniCanvas);
  const dock = h('aside.cx-ob-dock', { hidden: true });
  const body = h('div.cx-ob-body', null, canvasWrap, dock);

  wrap.append(topBar, body);

  // ---------- Selection & Inspector Dock (ZERO hover popups!) ----------
  function filteredRels() {
    return activeKind === 'all' ? allRels : allRels.filter((r) => r.kind === activeKind);
  }

  function computeRipple(focusId) {
    const rels = filteredRels();
    const upNodes = new Set();
    const dnNodes = new Set();
    const upEdges = new Set();
    const dnEdges = new Set();
    if (!focusId) return { upNodes, dnNodes, upEdges, dnEdges };

    if (focusId.startsWith('MB:')) {
      const mbId = focusId.slice(3);
      const mb = mbById.get(mbId);
      const own = new Set((mb && mb.blockIds) || []);
      for (const r of rels) {
        if (own.has(r.from) && !own.has(r.to)) { dnEdges.add(r); dnNodes.add(r.to); }
        else if (own.has(r.to) && !own.has(r.from)) { upEdges.add(r); upNodes.add(r.from); }
        else if (own.has(r.from) && own.has(r.to)) { dnEdges.add(r); }
      }
      return { upNodes, dnNodes, upEdges, dnEdges, own };
    }

    // BFS upstream & downstream up to hopDepth
    let frontUp = new Set([focusId]);
    let frontDn = new Set([focusId]);
    for (let h = 0; h < hopDepth; h++) {
      const nextUp = new Set();
      const nextDn = new Set();
      for (const r of rels) {
        if (frontUp.has(r.to) && !upNodes.has(r.from) && r.from !== focusId) {
          upNodes.add(r.from); upEdges.add(r); nextUp.add(r.from);
        }
        if (frontDn.has(r.from) && !dnNodes.has(r.to) && r.to !== focusId) {
          dnNodes.add(r.to); dnEdges.add(r); nextDn.add(r.to);
        }
      }
      frontUp = nextUp;
      frontDn = nextDn;
    }
    return { upNodes, dnNodes, upEdges, dnEdges };
  }

  function selectEntity(id) {
    selectedId = id;
    renderDock();
  }

  function renderDock() {
    clear(dock);
    if (!selectedId) {
      dock.hidden = true;
      return;
    }
    dock.hidden = false;

    const closeBtn = h('button.btn.ghost.sm.icon', { onclick: () => selectEntity(null), title: 'Close inspector' }, icon('x', 14));

    if (selectedId.startsWith('MB:')) {
      const mb = mbById.get(selectedId.slice(3));
      if (!mb) { dock.hidden = true; return; }
      const raw = mb.raw;
      const kids = mb.blockIds.map((id) => blockById.get(id)).filter(Boolean);
      dock.append(
        h('div.cx-ob-dock-hd', null,
          h('span.cx-pill', { style: { borderColor: mb.color, color: mb.color } }, mb.id),
          h('span.cx-blk-span', null, `${kids.length} brackets · ${mb.loc} LOC`),
          closeBtn),
        h('h3.cx-ob-dock-t', null, raw.title),
        h('p.cx-ob-dock-p', null, raw.core_purpose || ''),
        raw.architecture_role ? h('p.cx-ob-dock-p.dim', null, raw.architecture_role) : null,
        raw.key_outcomes ? h('div.cx-kv', null, h('div.cx-kv-k', null, 'Key Outcomes'), raw.key_outcomes) : null,
        h('div.cx-ob-dock-acts', null,
          h('button.btn.brand.sm', { onclick: () => { targetCam = { x: mb.cx ?? mb.x, y: mb.cy ?? mb.y, z: 1.2 }; } }, 'Zoom into cluster')),
        h('div.cx-kv-k', { style: { marginTop: '12px' } }, `Child Brackets (${kids.length})`),
        h('div.cx-ob-dock-list', null, kids.map((k) =>
          h('button.cx-ob-chip', { onclick: () => flyToNode(k.id, 1.35) },
            h('span.cx-bdot', { style: { background: hexOf(k.hue) } }),
            h('strong.mono', null, k.id),
            h('span.ellipsis', null, k.title)))));
      return;
    }

    const n = nodeById.get(selectedId);
    if (!n) { dock.hidden = true; return; }
    const b = n.raw;
    const mb = mbById.get(n.mbId);
    const rels = filteredRels();
    const ups = rels.filter((r) => r.to === b.id);
    const dns = rels.filter((r) => r.from === b.id);
    const cell = cellsByIdx.get(b.cell_index);
    const codeLines = cell ? cell.lines.filter((l) => l.n >= b.start_line && l.n <= b.end_line) : [];

    dock.append(
      h('div.cx-ob-dock-hd', null,
        h('span.cx-pill', { style: { borderColor: n.color, color: n.color } }, b.id),
        mb ? h('button.cx-pill', { style: { cursor: 'pointer' }, onclick: () => flyToNode(mb.id) }, `${mb.id}`) : null,
        h('span.cx-blk-span', null, `${b.cell_label} · L${b.start_line}–L${b.end_line}`),
        closeBtn),
      h('h3.cx-ob-dock-t', null, b.title),
      h('p.cx-ob-dock-p', null, b.core_purpose || ''),
      b.codebase_role ? h('p.cx-ob-dock-p.dim', null, b.codebase_role) : null,
      b.output_evidence ? h('div.cx-kv', { style: { marginBottom: '8px' } }, h('div.cx-kv-k', null, 'Execution Output Link'), b.output_evidence) : null,
      h('div.cx-ob-dock-acts', null,
        h('button.btn.brand.sm', { onclick: () => onJumpBlock && onJumpBlock(b.id) }, 'Open Code Cell →'),
        h('button.btn.ghost.sm', { onclick: () => { targetCam = { x: n.x, y: n.y, z: 2.65 }; } }, 'Code Lens')),
      ups.length ? h('div', { style: { marginTop: '12px' } },
        h('div.cx-kv-k', null, `← Upstream (${ups.length})`),
        h('div.cx-ob-dock-list', null, ups.map((r) => {
          const fb = blockById.get(r.from);
          return h('button.cx-ob-chip.up', { onclick: () => flyToNode(r.from, Math.max(cam.z, 1.15)) },
            h('span.cx-ob-rk', null, r.kind),
            h('strong.mono', null, r.from),
            h('span.ellipsis', null, fb ? fb.title : r.why));
        }))) : null,
      dns.length ? h('div', { style: { marginTop: '10px' } },
        h('div.cx-kv-k', null, `→ Downstream (${dns.length})`),
        h('div.cx-ob-dock-list', null, dns.map((r) => {
          const tb = blockById.get(r.to);
          return h('button.cx-ob-chip.dn', { onclick: () => flyToNode(r.to, Math.max(cam.z, 1.15)) },
            h('span.cx-ob-rk', null, r.kind),
            h('strong.mono', null, r.to),
            h('span.ellipsis', null, tb ? tb.title : r.why));
        }))) : null,
      codeLines.length ? h('div', { style: { marginTop: '12px' } },
        h('div.cx-kv-k', null, `Code Preview (${codeLines.length} lines)`),
        h('pre.cx-ob-pre', null, codeLines.slice(0, 16).map((l) => `${String(l.n).padStart(4)}  ${l.text}`).join('\n') + (codeLines.length > 16 ? `\n  … +${codeLines.length - 16} more lines` : ''))) : null);
  }

  // ---------- Coordinate transforms & hit-testing ----------
  const ctx = canvas.getContext('2d');
  const mctx = miniCanvas.getContext('2d');
  let W = 800, H = 540, dpr = 1;

  function resize() {
    const r = canvasWrap.getBoundingClientRect();
    W = Math.max(240, r.width);
    H = Math.max(320, r.height);
    dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    canvas.style.width = W + 'px';
    canvas.style.height = H + 'px';
  }
  const w2s = (wx, wy) => ({ x: (wx - cam.x) * cam.z + W / 2, y: (wy - cam.y) * cam.z + H / 2 });
  const s2w = (sx, sy) => ({ x: (sx - W / 2) / cam.z + cam.x, y: (sy - H / 2) / cam.z + cam.y });

  function hitTest(sx, sy) {
    const p = s2w(sx, sy);
    // At Galaxy altitude, hit Multi-Block planets first
    if (cam.z < 0.55) {
      for (let i = mbNodes.length - 1; i >= 0; i--) {
        const mb = mbNodes[i];
        const mx = mb.cx ?? mb.x, my = mb.cy ?? mb.y;
        const pr = Math.max(36, Math.min(82, 26 + Math.sqrt(mb.loc) * 2.2));
        if (Math.hypot(p.x - mx, p.y - my) <= pr + 10 / cam.z) return { kind: 'mb', obj: mb, id: 'MB:' + mb.id };
      }
      return null;
    }
    // At Constellation / Solar / Code Lens, hit Block nodes first
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      const pad = cam.z >= 2.35 ? Math.max(n.r, 56) : n.r + 7 / cam.z;
      if (Math.hypot(p.x - n.x, p.y - n.y) <= pad) return { kind: 'block', obj: n, id: n.id };
    }
    // Then Multi-Block header badges
    for (const mb of mbNodes) {
      const mx = mb.cx ?? mb.x, my = (mb.cy ?? mb.y) - (mb.auraR || mb.r) - 10;
      if (Math.abs(p.x - mx) < 110 / cam.z && Math.abs(p.y - my) < 22 / cam.z) return { kind: 'mb', obj: mb, id: 'MB:' + mb.id };
    }
    return null;
  }

  // ---------- Pointer & Wheel Controls (Pan, Zoom, Node Drag, Click, Double-Click) ----------
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    targetCam = null;
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const before = s2w(sx, sy);
    const factor = Math.exp(-e.deltaY * 0.0014);
    cam.z = Math.max(0.18, Math.min(3.6, cam.z * factor));
    const after = s2w(sx, sy);
    cam.x += before.x - after.x;
    cam.y += before.y - after.y;
  }, { passive: false });

  canvas.addEventListener('pointerdown', (e) => {
    targetCam = null;
    movedDrag = false;
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const hit = hitTest(sx, sy);
    canvas.setPointerCapture(e.pointerId);
    if (hit && hit.kind === 'block') {
      dragging = hit.obj;
      simEnergy = 1;
    } else {
      panning = { sx: e.clientX, sy: e.clientY, cx: cam.x, cy: cam.y };
    }
  });

  canvas.addEventListener('pointermove', (e) => {
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    if (dragging) {
      movedDrag = true;
      const w = s2w(sx, sy);
      dragging.x = w.x;
      dragging.y = w.y;
      simEnergy = 0.8;
      return;
    }
    if (panning) {
      const dx = e.clientX - panning.sx;
      const dy = e.clientY - panning.sy;
      if (Math.hypot(dx, dy) > 3) movedDrag = true;
      cam.x = panning.cx - dx / cam.z;
      cam.y = panning.cy - dy / cam.z;
      return;
    }
    const hit = hitTest(sx, sy);
    hoveredId = hit ? hit.id : null;
    canvas.style.cursor = hit ? 'pointer' : 'grab';
    if (hit && hit.kind === 'block') {
      const b = hit.obj.raw;
      hudLine.textContent = `${b.id} · ${b.title} · ${b.cell_label} (L${b.start_line}–L${b.end_line}) · Click to inspect · Double-click to open code`;
    } else if (hit && hit.kind === 'mb') {
      const mb = hit.obj;
      hudLine.textContent = `${mb.id} · ${mb.raw.title} · ${mb.blockIds.length} brackets · ${mb.loc} LOC · Click to inspect · Zoom in to explore`;
    } else {
      hudLine.textContent = 'Drag to pan · Scroll to semantic-zoom (Galaxy → Nodes → Sub-Blocks → Code Lens) · Drag any node · Click to inspect';
    }
  });

  canvas.addEventListener('pointerup', (e) => {
    const wasMoved = movedDrag;
    dragging = null;
    panning = null;
    if (wasMoved) return;
    const rect = canvas.getBoundingClientRect();
    const hit = hitTest(e.clientX - rect.left, e.clientY - rect.top);
    if (hit) {
      selectEntity(hit.id);
    } else {
      selectEntity(null);
    }
  });

  canvas.addEventListener('dblclick', (e) => {
    const rect = canvas.getBoundingClientRect();
    const hit = hitTest(e.clientX - rect.left, e.clientY - rect.top);
    if (!hit) { fitCamera(false); return; }
    if (hit.kind === 'block') {
      onJumpBlock && onJumpBlock(hit.obj.id);
    } else if (hit.kind === 'mb') {
      targetCam = { x: hit.obj.cx ?? hit.obj.x, y: hit.obj.cy ?? hit.obj.y, z: 1.05 };
      selectEntity(hit.id);
    }
  });

  // Minimap click-to-fly
  miniCanvas.addEventListener('click', (e) => {
    const r = miniCanvas.getBoundingClientRect();
    const mx = (e.clientX - r.left) / r.width;
    const my = (e.clientY - r.top) / r.height;
    if (miniBounds) {
      targetCam = {
        x: miniBounds.minX + mx * (miniBounds.maxX - miniBounds.minX),
        y: miniBounds.minY + my * (miniBounds.maxY - miniBounds.minY),
        z: cam.z,
      };
    }
  });

  let miniBounds = null;

  // ---------- 60fps Canvas Renderer ----------
  function draw() {
    if (destroyed) return;
    rafId = requestAnimationFrame(draw);
    clock += 0.016;

    // Smooth camera fly-to
    if (targetCam) {
      cam.x += (targetCam.x - cam.x) * 0.14;
      cam.y += (targetCam.y - cam.y) * 0.14;
      cam.z += (targetCam.z - cam.z) * 0.14;
      if (Math.hypot(targetCam.x - cam.x, targetCam.y - cam.y) < 0.8 && Math.abs(targetCam.z - cam.z) < 0.005) {
        cam = { ...targetCam };
        targetCam = null;
      }
    }
    if (simEnergy > 0.04) stepPhysics(1);

    // Update altitude pill
    const altText = cam.z < 0.55
      ? `GALAXY · ${mbNodes.length} Multi-Blocks (${Math.round(cam.z * 100)}%)`
      : cam.z < 1.35
        ? `CONSTELLATION · ${nodes.length} Brackets (${Math.round(cam.z * 100)}%)`
        : cam.z < 2.35
          ? `SOLAR · Sub-Blocks (${Math.round(cam.z * 100)}%)`
          : `CODE LENS · Inline LOC (${Math.round(cam.z * 100)}%)`;
    if (altitudePill.textContent !== altText) altitudePill.textContent = altText;

    const isLight = document.documentElement.dataset.theme === 'light';
    const bgColor = isLight ? '#FAFAFA' : '#050507';
    const inkColor = isLight ? '#09090B' : '#F5F5F7';
    const dimInk = isLight ? '#52525B' : '#A1A1AA';
    const faintInk = isLight ? 'rgba(9,9,11,0.16)' : 'rgba(255,255,255,0.14)';

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = bgColor;
    ctx.fillRect(0, 0, W, H);

    // Subtle infinite space dot grid
    const gridWorld = cam.z < 0.5 ? 120 : cam.z < 1.5 ? 60 : 30;
    const step = gridWorld * cam.z;
    if (step >= 16) {
      const ox = ((-cam.x * cam.z + W / 2) % step + step) % step;
      const oy = ((-cam.y * cam.z + H / 2) % step + step) % step;
      ctx.fillStyle = isLight ? 'rgba(9,9,11,0.06)' : 'rgba(255,255,255,0.055)';
      for (let gx = ox; gx < W; gx += step) {
        for (let gy = oy; gy < H; gy += step) {
          ctx.fillRect(gx, gy, 1.4, 1.4);
        }
      }
    }

    const focusId = selectedId || hoveredId;
    const ripple = computeRipple(focusId);
    const rels = filteredRels();

    // ---------- ALTITUDE 1: GALAXY VIEW (Multi-Block Planets + Bundled Highways) ----------
    if (cam.z < 0.55) {
      const mbEdges = buildMbEdges(rels);
      for (const e of mbEdges) {
        const a = mbById.get(e.from), b = mbById.get(e.to);
        if (!a || !b) continue;
        const p1 = w2s(a.cx ?? a.x, a.cy ?? a.y);
        const p2 = w2s(b.cx ?? b.x, b.cy ?? b.y);
        const mx = (p1.x + p2.x) / 2 - (p2.y - p1.y) * 0.14;
        const my = (p1.y + p2.y) / 2 + (p2.x - p1.x) * 0.14;
        const hot = focusId === 'MB:' + e.from || focusId === 'MB:' + e.to;
        ctx.beginPath();
        ctx.moveTo(p1.x, p1.y);
        ctx.quadraticCurveTo(mx, my, p2.x, p2.y);
        ctx.strokeStyle = hot ? (focusId === 'MB:' + e.to ? HUE_HEX.mint : HUE_HEX.sky) : hexRgba(a.color, focusId ? 0.12 : 0.34);
        ctx.lineWidth = Math.min(8, 1.5 + e.count * 0.75);
        ctx.stroke();

        // Flowing photon dot along highway
        const t = (clock * 0.45 + e.count * 0.17) % 1;
        const qx = (1 - t) * (1 - t) * p1.x + 2 * (1 - t) * t * mx + t * t * p2.x;
        const qy = (1 - t) * (1 - t) * p1.y + 2 * (1 - t) * t * my + t * t * p2.y;
        ctx.beginPath();
        ctx.arc(qx, qy, hot ? 3.5 : 2.3, 0, Math.PI * 2);
        ctx.fillStyle = hot ? inkColor : a.color;
        ctx.fill();

        // Highway count badge
        ctx.fillStyle = bgColor;
        ctx.beginPath();
        ctx.arc(mx, my, 10, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = hot ? HUE_HEX.sky : faintInk;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = inkColor;
        ctx.font = '600 10px ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(String(e.count), mx, my);
      }

      for (const mb of mbNodes) {
        const p = w2s(mb.cx ?? mb.x, mb.cy ?? mb.y);
        const pr = Math.max(22, Math.min(54, (22 + Math.sqrt(mb.loc) * 1.9) * cam.z * 1.6));
        const hot = focusId === 'MB:' + mb.id;
        // Nebula glow
        const g = ctx.createRadialGradient(p.x, p.y, pr * 0.2, p.x, p.y, pr * 2.1);
        g.addColorStop(0, hexRgba(mb.color, hot ? 0.38 : 0.2));
        g.addColorStop(1, 'rgba(0,0,0,0)');
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.arc(p.x, p.y, pr * 2.1, 0, Math.PI * 2);
        ctx.fill();

        ctx.beginPath();
        ctx.arc(p.x, p.y, pr, 0, Math.PI * 2);
        ctx.fillStyle = hexRgba(mb.color, 0.2);
        ctx.fill();
        ctx.lineWidth = hot ? 2.6 : 1.5;
        ctx.strokeStyle = mb.color;
        ctx.stroke();

        ctx.fillStyle = inkColor;
        ctx.font = '600 11.5px ui-monospace, monospace';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(mb.id, p.x, p.y - 6);
        ctx.fillStyle = dimInk;
        ctx.font = '500 10px -apple-system, Inter, sans-serif';
        ctx.fillText(`${mb.blockIds.length} blk · ${mb.loc} LOC`, p.x, p.y + 8);

        ctx.fillStyle = inkColor;
        ctx.font = '600 12px -apple-system, Inter, sans-serif';
        ctx.fillText(mb.raw.title.slice(0, 34), p.x, p.y + pr + 15);
      }
      ctx.restore();
      drawMinimap();
      return;
    }

    // ---------- ALTITUDE 2, 3, 4: CONSTELLATION / SOLAR / CODE LENS ----------
    // 1) Multi-Block Nebula Auras
    for (const mb of mbNodes) {
      const p = w2s(mb.cx ?? mb.x, mb.cy ?? mb.y);
      const r = (mb.auraR || mb.r) * cam.z;
      const g = ctx.createRadialGradient(p.x, p.y, r * 0.1, p.x, p.y, r);
      g.addColorStop(0, hexRgba(mb.color, isLight ? 0.09 : 0.085));
      g.addColorStop(1, hexRgba(mb.color, 0.01));
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
      ctx.fill();

      ctx.save();
      ctx.setLineDash([5, 6]);
      ctx.strokeStyle = hexRgba(mb.color, focusId === 'MB:' + mb.id ? 0.72 : 0.24);
      ctx.lineWidth = focusId === 'MB:' + mb.id ? 1.8 : 1;
      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // Cluster title crown
      ctx.fillStyle = mb.color;
      ctx.font = '600 11px ui-monospace, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'bottom';
      ctx.fillText(`${mb.id} · ${mb.raw.title}`, p.x, p.y - r - 6);
    }

    // 2) Curved Relation Edges
    for (const r of rels) {
      const a = nodeById.get(r.from), b = nodeById.get(r.to);
      if (!a || !b) continue;
      const isUp = ripple.upEdges.has(r);
      const isDn = ripple.dnEdges.has(r);
      const hot = isUp || isDn;
      if (focusId && !hot && rels.length > 80) continue; // ultra-clean on giant repos

      const p1 = w2s(a.x, a.y);
      const p2 = w2s(b.x, b.y);
      if (Math.max(p1.x, p2.x) < -80 || Math.min(p1.x, p2.x) > W + 80 || Math.max(p1.y, p2.y) < -80 || Math.min(p1.y, p2.y) > H + 80) continue;

      const dx = p2.x - p1.x, dy = p2.y - p1.y;
      const mx = (p1.x + p2.x) / 2 - dy * 0.14;
      const my = (p1.y + p2.y) / 2 + dx * 0.14;

      ctx.beginPath();
      ctx.moveTo(p1.x, p1.y);
      ctx.quadraticCurveTo(mx, my, p2.x, p2.y);
      if (hot) {
        ctx.strokeStyle = isUp ? HUE_HEX.mint : HUE_HEX.sky;
        ctx.lineWidth = 2.1;
      } else {
        ctx.strokeStyle = isLight
          ? `rgba(9,9,11,${focusId ? 0.04 : 0.13})`
          : `rgba(255,255,255,${focusId ? 0.04 : 0.13})`;
        ctx.lineWidth = 1.05;
      }
      ctx.stroke();

      // Animated directional photon + kind label on active focused edges
      if (hot) {
        const t = (clock * 0.72) % 1;
        const qx = (1 - t) * (1 - t) * p1.x + 2 * (1 - t) * t * mx + t * t * p2.x;
        const qy = (1 - t) * (1 - t) * p1.y + 2 * (1 - t) * t * my + t * t * p2.y;
        ctx.beginPath();
        ctx.arc(qx, qy, 3.2, 0, Math.PI * 2);
        ctx.fillStyle = isUp ? HUE_HEX.mint : HUE_HEX.sky;
        ctx.fill();

        if (cam.z >= 0.75) {
          ctx.fillStyle = isUp ? HUE_HEX.mint : HUE_HEX.sky;
          ctx.font = '600 9.5px ui-monospace, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(r.kind, mx, my);
        }
      }
    }

    // 3) Altitude 3 (Solar): Orbiting Sub-Block Moons when zoom >= 1.35
    if (cam.z >= 1.35) {
      const alpha = Math.min(1, (cam.z - 1.35) / 0.35);
      for (const sn of subNodes) {
        const parent = nodeById.get(sn.parentId);
        if (!parent) continue;
        const wx = parent.x + Math.cos(sn.angle) * sn.orbit;
        const wy = parent.y + Math.sin(sn.angle) * sn.orbit;
        const p = w2s(wx, wy);
        const pp = w2s(parent.x, parent.y);
        if (p.x < -60 || p.x > W + 60 || p.y < -60 || p.y > H + 60) continue;

        ctx.beginPath();
        ctx.moveTo(pp.x, pp.y);
        ctx.lineTo(p.x, p.y);
        ctx.strokeStyle = hexRgba(sn.color, 0.25 * alpha);
        ctx.lineWidth = 1;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(p.x, p.y, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = hexRgba(sn.color, 0.85 * alpha);
        ctx.fill();

        ctx.fillStyle = isLight ? `rgba(9,9,11,${0.75 * alpha})` : `rgba(245,245,247,${0.78 * alpha})`;
        ctx.font = '500 10px -apple-system, Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        ctx.fillText(`${sn.id} ${sn.raw.title.slice(0, 22)}`, p.x, p.y + 7);
      }
    }

    // 4) Block Star Nodes (or Altitude 4 Inline Code Lens Cards!)
    for (const n of nodes) {
      const p = w2s(n.x, n.y);
      const sr = Math.max(5, n.r * cam.z);
      if (p.x < -160 || p.x > W + 160 || p.y < -160 || p.y > H + 160) continue;

      const isSelf = focusId === n.id;
      const isUp = ripple.upNodes.has(n.id);
      const isDn = ripple.dnNodes.has(n.id);
      const isOwnMb = ripple.own && ripple.own.has(n.id);
      const matchQ = !query || `${n.id} ${n.raw.title} ${n.raw.core_purpose} ${n.raw.codebase_role}`.toLowerCase().includes(query);
      const bright = isSelf || isUp || isDn || isOwnMb || (!focusId && matchQ);
      const nodeAlpha = bright ? 1 : (query && !matchQ ? 0.14 : 0.24);

      // Altitude 4: CODE LENS — zoom >= 2.35 transforms focused/visible nodes into crisp live code cards!
      if (cam.z >= 2.35 && bright) {
        const cell = cellsByIdx.get(n.raw.cell_index);
        const lines = cell ? cell.lines.filter((l) => l.n >= n.raw.start_line && l.n <= n.raw.end_line).slice(0, 6) : [];
        const cw = 270;
        const ch = 46 + lines.length * 14;
        const rx = p.x - cw / 2;
        const ry = p.y - ch / 2;
        ctx.save();
        ctx.globalAlpha = Math.min(1, (cam.z - 2.3) / 0.25);
        ctx.fillStyle = isLight ? '#FFFFFF' : '#0B0B0F';
        ctx.strokeStyle = isSelf ? n.color : (isUp ? HUE_HEX.mint : isDn ? HUE_HEX.sky : hexRgba(n.color, 0.65));
        ctx.lineWidth = isSelf ? 2 : 1.2;
        ctx.beginPath();
        ctx.roundRect(rx, ry, cw, ch, 10);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = n.color;
        ctx.font = '600 10.5px ui-monospace, monospace';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'top';
        ctx.fillText(`${n.id} · ${n.raw.cell_label} (L${n.raw.start_line}–L${n.raw.end_line})`, rx + 10, ry + 8);
        ctx.fillStyle = inkColor;
        ctx.font = '600 11.5px -apple-system, Inter, sans-serif';
        ctx.fillText(n.raw.title.slice(0, 36), rx + 10, ry + 23);

        ctx.fillStyle = dimInk;
        ctx.font = '400 10px ui-monospace, monospace';
        lines.forEach((l, li) => {
          ctx.fillText(`${String(l.n).padStart(3)} ${l.text.slice(0, 36)}`, rx + 10, ry + 42 + li * 14);
        });
        ctx.restore();
        continue;
      }

      // Standard Obsidian Star Node
      ctx.save();
      ctx.globalAlpha = nodeAlpha;
      if (isSelf || isUp || isDn || n.deg >= 4) {
        const g = ctx.createRadialGradient(p.x, p.y, sr * 0.2, p.x, p.y, sr * 2.4);
        const haloC = isUp ? HUE_HEX.mint : isDn ? HUE_HEX.sky : n.color;
        g.addColorStop(0, hexRgba(haloC, isSelf ? 0.55 : 0.28));
        g.addColorStop(1, 'rgba(0,0,0,0)');
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.arc(p.x, p.y, sr * 2.4, 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.beginPath();
      ctx.arc(p.x, p.y, sr, 0, Math.PI * 2);
      ctx.fillStyle = isSelf ? n.color : hexRgba(n.color, isLight ? 0.22 : 0.28);
      ctx.fill();
      ctx.lineWidth = isSelf ? 2.5 : (isUp || isDn ? 2 : 1.4);
      ctx.strokeStyle = isUp ? HUE_HEX.mint : isDn ? HUE_HEX.sky : n.color;
      ctx.stroke();

      // Inner ID inside bigger nodes
      if (sr >= 11) {
        ctx.fillStyle = isSelf ? '#000' : inkColor;
        ctx.font = `600 ${Math.min(11, Math.max(8.5, sr * 0.55))}px ui-monospace, monospace`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(n.id, p.x, p.y);
      }

      // Smart label de-cluttering (Google Maps style: always show focused/connected, or hub/zoomed-in nodes)
      const showLabel = isSelf || isUp || isDn || cam.z >= 0.9 || (cam.z >= 0.68 && (nodes.length <= 45 || n.deg >= 3));
      if (showLabel) {
        ctx.fillStyle = inkColor;
        ctx.font = `${isSelf ? '600' : '500'} ${cam.z >= 1.25 ? 11.5 : 10.5}px -apple-system, Inter, sans-serif`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        const txt = sr < 11 ? `${n.id} · ${n.raw.title.slice(0, 22)}` : n.raw.title.slice(0, 26);
        ctx.fillText(txt, p.x, p.y + sr + 5);
      }
      ctx.restore();
    }

    ctx.restore();
    drawMinimap();
  }

  function drawMinimap() {
    if (!nodes.length) return;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of nodes) {
      minX = Math.min(minX, n.x - 80); maxX = Math.max(maxX, n.x + 80);
      minY = Math.min(minY, n.y - 80); maxY = Math.max(maxY, n.y + 80);
    }
    miniBounds = { minX, maxX, minY, maxY };
    const mw = miniCanvas.width, mh = miniCanvas.height;
    const isLight = document.documentElement.dataset.theme === 'light';
    mctx.fillStyle = isLight ? 'rgba(250,250,250,0.92)' : 'rgba(10,10,14,0.9)';
    mctx.fillRect(0, 0, mw, mh);

    const sx = (x) => ((x - minX) / Math.max(1, maxX - minX)) * (mw - 12) + 6;
    const sy = (y) => ((y - minY) / Math.max(1, maxY - minY)) * (mh - 12) + 6;

    for (const n of nodes) {
      mctx.fillStyle = selectedId === n.id ? '#FFFFFF' : n.color;
      mctx.beginPath();
      mctx.arc(sx(n.x), sy(n.y), selectedId === n.id ? 3 : 1.8, 0, Math.PI * 2);
      mctx.fill();
    }
    // Viewport rectangle
    const tl = s2w(0, 0), br = s2w(W, H);
    mctx.strokeStyle = HUE_HEX.sky;
    mctx.lineWidth = 1;
    mctx.strokeRect(sx(tl.x), sy(tl.y), Math.max(6, sx(br.x) - sx(tl.x)), Math.max(6, sy(br.y) - sy(tl.y)));
  }

  const ro = new ResizeObserver(() => resize());
  ro.observe(canvasWrap);
  requestAnimationFrame(() => {
    resize();
    fitCamera(true);
    draw();
  });

  function setSearch(q) {
    query = (q || '').trim().toLowerCase();
  }
  function destroy() {
    destroyed = true;
    cancelAnimationFrame(rafId);
    ro.disconnect();
  }

  return { el: wrap, setSearch, destroy, flyToNode };
}
