// Code Codex view: 2-agent multi-pass hierarchical code explorer.
// Agent 1 (Vyakhya) -> tappable disclosure triangle beside EVERY line of code (zero clutter until tapped).
// Agent 2 (Rachana) -> multi-pass dynamic functional brackets + nested sub-blocks + Multi-Blocks + cross-bracket links.

import { h, icon, clear, replace } from './dom.js';
import { get, post, del, enc, getToken } from './api.js';
import { subscribe } from './store.js';

const HUE_VAR = {
  sky: 'var(--sky)',
  mint: 'var(--mint)',
  lilac: 'var(--lilac)',
  sun: 'var(--sun)',
  rose: 'var(--rose)',
  coral: 'var(--coral)',
};
const hueOf = (x) => HUE_VAR[x] || 'var(--sky)';

export function createCodex() {
  let active = false;
  let jobs = [];
  let modelsInfo = { deep: '', reader: '' };
  let selectedId = null;
  let art = null; // full artifact JSON for selectedId
  let subView = 'code'; // 'code' | 'tree' | 'relations' | 'see'
  let seKind = 'all';
  let seQuiet = false;
  let seZoom = 1;
  let sePopEl = null;
  let search = '';
  let showPaste = false;
  let pendingFile = null;
  let busyUpload = false;
  let refreshTimer = 0;

  // Interactive toggle state (preserved across live updates!)
  const openLoc = new Set();
  const openBlk = new Set();
  const openMb = new Set();
  const openOut = new Set();

  const el = h('section.view.cx-view');

  // --- Top bar ---
  const modelPill = h('span.cx-pill', null, '2 Agents');
  const header = h('div.cx-top', null,
    h('div', null,
      h('h2', null, 'Code Codex'),
      h('div.cx-sub', null, 'Drop a PDF, notebook, or code file — Vyakhya explains every LOC (▸) while Rachana dynamically brackets blocks & multi-blocks across passes.')),
    modelPill);

  // --- Intake / Upload card ---
  const fileLabel = h('span.cx-drop-name', null, 'Choose PDF, .ipynb, or source file…');
  const fileInput = h('input', {
    type: 'file',
    accept: '.pdf,.ipynb,.py,.js,.ts,.tsx,.jsx,.c,.cpp,.h,.cu,.rs,.go,.java,.sh,.md,.txt',
    onchange: () => {
      pendingFile = fileInput.files && fileInput.files[0] ? fileInput.files[0] : null;
      fileLabel.textContent = pendingFile
        ? `${pendingFile.name} (${(pendingFile.size / (1024 * 1024)).toFixed(2)} MB)`
        : 'Choose PDF, .ipynb, or source file…';
    },
  });
  const dropZone = h('label.cx-drop', {
    ondragover: (e) => { e.preventDefault(); dropZone.classList.add('drag'); },
    ondragleave: () => dropZone.classList.remove('drag'),
    ondrop: (e) => {
      e.preventDefault();
      dropZone.classList.remove('drag');
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        pendingFile = e.dataTransfer.files[0];
        fileLabel.textContent = `${pendingFile.name} (${(pendingFile.size / (1024 * 1024)).toFixed(2)} MB)`;
      }
    },
  }, icon('file', 16), fileLabel, h('span.cx-drop-hint', null, 'PDF · ipynb · code'), fileInput);

  const startBtn = h('button.btn.brand', { onclick: () => handleStart() }, icon('spark', 15), 'Analyze with 2 Agents');
  const pasteToggle = h('button.btn.ghost', {
    onclick: () => { showPaste = !showPaste; pasteArea.hidden = !showPaste; },
  }, 'Paste code');
  const cellStartIn = h('input.cx-num', { type: 'number', min: 0, placeholder: '0', title: 'Optional start cell index' });
  const cellEndIn = h('input.cx-num', { type: 'number', min: 0, placeholder: 'all', title: 'Optional end cell index' });
  const pasteArea = h('textarea.cx-paste', { hidden: true, placeholder: 'Paste code or notebook transcript here…' });
  const intakeErr = h('div', { style: { color: 'var(--coral)', fontSize: '12px', marginTop: '8px' }, hidden: true });

  const intakeCard = h('div.cx-intake', null,
    h('div.cx-intake-row', null, dropZone, pasteToggle, startBtn),
    h('div.cx-opts', null,
      h('span', null, 'Cell range (optional, great for sampling 100+ page PDFs):'),
      h('span', null, 'from'), cellStartIn,
      h('span', null, 'to'), cellEndIn),
    pasteArea,
    intakeErr);

  const jobsBar = h('div.cx-jobs');
  const workspace = h('div');

  el.append(header, intakeCard, jobsBar, workspace);

  // --- Helpers ---
  function setErr(msg) {
    intakeErr.textContent = msg || '';
    intakeErr.hidden = !msg;
  }

  async function uploadFile(file) {
    const headers = { 'Content-Type': 'application/octet-stream' };
    const tok = getToken();
    if (tok) headers.Authorization = `Bearer ${tok}`;
    const res = await fetch(`/api/codex/upload?name=${enc(file.name)}`, { method: 'POST', headers, body: file });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Upload failed (${res.status})`);
    return data;
  }

  async function handleStart() {
    if (busyUpload) return;
    setErr('');
    const cs = cellStartIn.value.trim() !== '' ? Number(cellStartIn.value) : null;
    const ce = cellEndIn.value.trim() !== '' ? Number(cellEndIn.value) : null;
    try {
      busyUpload = true;
      startBtn.disabled = true;
      let payload = {};
      if (pendingFile) {
        startBtn.textContent = 'Uploading…';
        const up = await uploadFile(pendingFile);
        payload = { upload_id: up.upload_id, title: pendingFile.name };
      } else if (pasteArea.value.trim()) {
        payload = { code: pasteArea.value, title: 'Pasted codebase' };
      } else {
        setErr('Pick a PDF / .ipynb / code file (or paste code) first.');
        return;
      }
      if (cs != null && Number.isFinite(cs)) payload.cell_start = cs;
      if (ce != null && Number.isFinite(ce)) payload.cell_end = ce;
      startBtn.textContent = 'Extracting & launching agents…';
      const created = await post('/api/codex', payload);
      pendingFile = null;
      fileInput.value = '';
      fileLabel.textContent = 'Choose PDF, .ipynb, or source file…';
      pasteArea.value = '';
      showPaste = false;
      pasteArea.hidden = true;
      selectedId = created.id;
      await refreshList();
      await loadJob(created.id);
    } catch (e) {
      setErr(e.message || String(e));
    } finally {
      busyUpload = false;
      startBtn.disabled = false;
      replace(startBtn, icon('spark', 15), 'Analyze with 2 Agents');
    }
  }

  async function refreshList() {
    try {
      const res = await get('/api/codex');
      jobs = res.jobs || [];
      modelsInfo = res.models || modelsInfo;
      const mLabel = modelsInfo.deep || modelsInfo.reader || 'waiting for models';
      modelPill.textContent = `2 Agents · ${mLabel}`;
      renderJobsBar();
      if (!selectedId && jobs.length) {
        selectedId = jobs[0].id;
        await loadJob(selectedId);
      } else if (!jobs.length) {
        art = null;
        renderWorkspace();
      }
    } catch { /* offline or unauth */ }
  }

  async function loadJob(id) {
    if (!id) return;
    selectedId = id;
    renderJobsBar();
    try {
      const next = await get(`/api/codex/${enc(id)}`);
      const firstLoad = !art || art.id !== next.id;
      art = next;
      if (firstLoad) {
        openLoc.clear();
        openBlk.clear();
        openMb.clear();
        openOut.clear();
        for (const m of (art.multiblocks || [])) openMb.add(m.id);
      } else {
        // Auto-open any newly synthesized multi-blocks
        for (const m of (art.multiblocks || [])) {
          if (openMb.size === 0) openMb.add(m.id);
        }
      }
      renderWorkspace();
    } catch { /* ignore */ }
  }

  function scheduleRefresh() {
    if (refreshTimer) return;
    refreshTimer = setTimeout(async () => {
      refreshTimer = 0;
      if (!active) return;
      await refreshList();
      if (selectedId) await loadJob(selectedId);
    }, 800);
  }

  function renderJobsBar() {
    clear(jobsBar);
    for (const j of jobs) {
      const chip = h('button', {
        class: 'cx-job-chip' + (j.id === selectedId ? ' active' : ''),
        onclick: () => loadJob(j.id),
      },
      h('span', { class: 'cx-dot ' + (j.status || '') }),
      h('span.cx-jname', null, j.title),
      h('span.mono', { style: { fontSize: '10.5px', opacity: '.75' } }, `${j.counts ? j.counts.lines_done : 0}/${j.counts ? j.counts.lines_total : 0}`));
      jobsBar.appendChild(chip);
    }
  }

  function hideSePop() {
    if (sePopEl) { sePopEl.remove(); sePopEl = null; }
  }

  function jumpToBlock(bid) {
    hideSePop();
    subView = 'code';
    openBlk.add(bid);
    renderWorkspace();
    requestAnimationFrame(() => {
      const target = document.getElementById('cx-blk-' + bid);
      if (target) {
        target.scrollIntoView({ behavior: 'smooth', block: 'center' });
        target.classList.add('flash');
        setTimeout(() => target.classList.remove('flash'), 1400);
      }
    });
  }

  function openArtifactUrl(path) {
    const tok = getToken();
    const sep = path.includes('?') ? '&' : '?';
    window.open(tok ? `${path}${sep}token=${enc(tok)}` : path, '_blank');
  }

  // --- Workspace renderer ---
  function renderWorkspace() {
    const savedScroll = el.scrollTop;
    const activeSearch = document.activeElement && document.activeElement.classList && document.activeElement.classList.contains('cx-search');
    const selStart = activeSearch ? document.activeElement.selectionStart : null;
    clear(workspace);
    if (!art) {
      workspace.appendChild(h('div.cx-empty', null,
        h('div', { style: { fontSize: '15px', fontWeight: '600', color: 'var(--ink)', marginBottom: '6px' } }, 'No Code Codex artifact yet'),
        h('div', null, 'Upload one of your long PDFs (with code cells & outputs) or a .ipynb notebook above. Vyakhya & Rachana will dissect it into a tappable line → block → multi-block artifact.')));
      return;
    }

    const doc = art.doc || { cells: [], stats: {} };
    const stats = doc.stats || {};
    const ag1 = (art.agents && art.agents.line_explainer) || {};
    const ag2 = (art.agents && art.agents.architect) || {};
    const p1 = ag1.total ? Math.min(100, Math.round(((ag1.done || 0) / ag1.total) * 100)) : 0;
    const p2 = ag2.status === 'done' ? 100
      : ag2.pass === 3 ? 90
      : ag2.pass === 2 ? 75
      : ag2.total ? Math.min(68, Math.round(((ag2.done || 0) / ag2.total) * 68)) : 5;

    // 1) 2-Agent Live Status Cards
    workspace.appendChild(h('div.cx-agents', null,
      h('div.cx-ag', { style: { '--ag-h': 'var(--sky)' } },
        h('div.cx-ag-top', null,
          h('span.cx-ag-name', null, `Agent 1 · ${ag1.name || 'Vyakhya'} (LOC Explainer)`),
          h('span.cx-ag-model', null, ag1.model || '')),
        h('div.cx-ag-det', null, `${ag1.detail || ag1.status || ''} · ${ag1.done || 0}/${ag1.total || 0} LOC`),
        h('div.cx-bar-track', null, h('div.cx-bar-fill', { style: { width: p1 + '%' } }))),
      h('div.cx-ag', { style: { '--ag-h': 'var(--lilac)' } },
        h('div.cx-ag-top', null,
          h('span.cx-ag-name', null, `Agent 2 · ${ag2.name || 'Rachana'} (Multi-Pass Architect)`),
          h('span.cx-ag-model', null, ag2.model || '')),
        h('div.cx-ag-det', null, ag2.detail || ag2.status || ''),
        h('div.cx-bar-track', null, h('div.cx-bar-fill', { style: { width: p2 + '%' } })))));

    // 2) Toolbar (View Switch, Search, Expand/Collapse, Pause/Resume, Artifact Export)
    const searchInput = h('input.cx-search', {
      value: search,
      placeholder: 'Search LOC, blocks, outputs…',
      oninput: (e) => { search = e.target.value; renderBody(); },
    });
    const viewBtn = (id, label) => h('button', {
      class: 'btn' + (subView === id ? ' brand' : ' ghost'),
      onclick: () => { subView = id; renderWorkspace(); },
    }, label);

    const actions = [];
    if (art.status === 'running' || art.status === 'queued') {
      actions.push(h('button.btn.ghost', { onclick: async () => { await post(`/api/codex/${enc(art.id)}/stop`); await loadJob(art.id); } }, icon('stop', 13), 'Pause'));
    } else if (art.status === 'paused' || art.status === 'failed') {
      actions.push(h('button.btn.brand', { onclick: async () => { await post(`/api/codex/${enc(art.id)}/resume`); await loadJob(art.id); } }, icon('play', 13), 'Resume'));
    }
    actions.push(
      h('button.btn.ghost', { onclick: () => openArtifactUrl(`/api/codex/${enc(art.id)}/artifact.html`) }, icon('eye', 14), 'Open Artifact'),
      h('button.btn.ghost', { onclick: () => openArtifactUrl(`/api/codex/${enc(art.id)}/artifact.html?download=1`) }, 'HTML'),
      h('button.btn.ghost', { onclick: () => openArtifactUrl(`/api/codex/${enc(art.id)}/artifact.json`) }, 'JSON'),
      h('button.btn.ghost', {
        title: 'Delete artifact',
        onclick: async () => {
          if (!confirm(`Delete Codex artifact "${art.title}"?`)) return;
          await del(`/api/codex/${enc(art.id)}`);
          selectedId = null; art = null;
          await refreshList();
        },
      }, icon('trash', 14)),
    );

    workspace.appendChild(h('div.cx-toolbar', null,
      h('div.cx-toolbar-g', null,
        viewBtn('code', `Code + Brackets (${stats.cells || 0})`),
        viewBtn('tree', `Multi-Blocks (${(art.multiblocks || []).length})`),
        viewBtn('relations', `Relations (${(art.relations || []).length})`),
        viewBtn('see', 'SeeEverything')),
      h('div.cx-toolbar-g', null,
        searchInput,
        h('button.btn.ghost', {
          onclick: () => { openLoc.clear(); openBlk.clear(); openOut.clear(); renderBody(); },
        }, 'Collapse all'),
        ...actions)));

    const bodyHost = h('div');
    workspace.appendChild(bodyHost);

    function renderBody() {
      hideSePop();
      clear(bodyHost);
      if (subView === 'tree') {
        bodyHost.appendChild(renderTreeView());
      } else if (subView === 'relations') {
        bodyHost.appendChild(renderRelationsView());
      } else if (subView === 'see') {
        bodyHost.appendChild(renderSeeEverything());
      } else {
        bodyHost.appendChild(renderCodeSplit());
      }
    }

    const blockById = new Map((art.blocks || []).map((b) => [b.id, b]));
    const mbById = new Map((art.multiblocks || []).map((m) => [m.id, m]));

    // --- View A: Hierarchy Tree (Multi-Blocks -> Blocks) ---
    function renderTreeView() {
      const wrap = h('div');
      if (art.architecture) {
        wrap.appendChild(h('div.cx-arch', null,
          h('div.cx-side-h', null, 'Global Architecture · Pass 2 Synthesis'),
          h('h3', null, art.architecture.headline || art.title),
          h('p', null, art.architecture.summary || '')));
      }
      const mbs = art.multiblocks || [];
      if (!mbs.length) {
        wrap.appendChild(h('div.cx-empty', null, 'Agent 2 (Rachana) is still running Pass 1 / Pass 2 to build Multi-Blocks…'));
        return wrap;
      }
      for (const mb of mbs) {
        const kids = (mb.block_ids || []).map((bid) => blockById.get(bid)).filter(Boolean);
        wrap.appendChild(h('div.cx-tree-card', { style: { '--h': hueOf(mb.hue) } },
          h('div.cx-tree-hd', null,
            h('span.cx-pill', { style: { borderColor: hueOf(mb.hue), color: hueOf(mb.hue) } }, mb.id),
            h('strong', { style: { fontSize: '15px' } }, mb.title),
            h('span.cx-blk-span', { style: { marginLeft: 'auto' } }, `${kids.length} brackets · L${mb.start_line}–L${mb.end_line}`)),
          h('p.cx-blk-p', null, mb.core_purpose || ''),
          mb.architecture_role ? h('p.cx-blk-p.muted', null, mb.architecture_role) : null,
          mb.key_outcomes ? h('div.cx-kv', { style: { marginTop: '6px' } }, h('div.cx-kv-k', null, 'Key Outcomes'), mb.key_outcomes) : null,
          (mb.relations || []).length ? h('div.cx-rels', null, (mb.relations || []).map((r) =>
            h('span.cx-pill', null, `→ ${r.kind} ${r.target}: ${r.why}`))) : null,
          h('div.cx-tree-kids', null, kids.map((b) =>
            h('button.cx-tree-blk', { style: { '--h': hueOf(b.hue) }, onclick: () => jumpToBlock(b.id) },
              h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center', marginBottom: '4px' } },
                h('span.cx-pill', { style: { borderColor: hueOf(b.hue), color: hueOf(b.hue) } }, b.id),
                h('span.cx-blk-span', null, `${b.cell_label} · L${b.start_line}–L${b.end_line}`)),
              h('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '3px' } }, b.title),
              h('div', { style: { fontSize: '12px', color: 'var(--ink-2)' } }, b.codebase_role || b.core_purpose))))));
      }
      return wrap;
    }

    // --- View B: Cross-Bracket Relations ---
    function renderRelationsView() {
      const wrap = h('div');
      const rels = art.relations || [];
      if (!rels.length) {
        wrap.appendChild(h('div.cx-empty', null, 'Cross-bracket relations will appear after Agent 2 finishes Pass 2.'));
        return wrap;
      }
      const q = search.trim().toLowerCase();
      for (const r of rels) {
        const fb = blockById.get(r.from);
        const tb = blockById.get(r.to);
        const text = `${r.from} ${r.to} ${r.kind} ${r.why} ${fb ? fb.title : ''} ${tb ? tb.title : ''}`.toLowerCase();
        if (q && !text.includes(q)) continue;
        wrap.appendChild(h('div.cx-rel-row', null,
          h('button.cx-rel-pill', { onclick: () => jumpToBlock(r.from) }, h('strong', null, r.from), fb ? ` ${fb.title}` : ''),
          h('span.cx-pill', { style: { color: 'var(--sky)', borderColor: 'var(--sky)' } }, `— ${r.kind} →`),
          h('button.cx-rel-pill', { onclick: () => jumpToBlock(r.to) }, h('strong', null, r.to), tb ? ` ${tb.title}` : ''),
          h('span', { style: { color: 'var(--ink-2)', flex: '1 1 240px' } }, r.why)));
      }
      return wrap;
    }

    // --- View D: SeeEverything (Interactive Visual Multi-Relations Graph) ---
    function renderSeeEverything() {
      const wrap = h('div');
      const blocks = art.blocks || [];
      if (!blocks.length) {
        wrap.appendChild(h('div.cx-empty', null, 'Agent 2 (Rachana) is still building brackets — SeeEverything lights up as soon as blocks arrive.'));
        return wrap;
      }

      const allRels = art.relations || [];
      const kindCounts = new Map();
      for (const r of allRels) kindCounts.set(r.kind, (kindCounts.get(r.kind) || 0) + 1);
      if (seKind !== 'all' && !kindCounts.has(seKind)) seKind = 'all';
      const rels = seKind === 'all' ? allRels : allRels.filter((r) => r.kind === seKind);

      // Build columns: Multi-Blocks if Pass 2 finished, else group Pass-1 blocks by Cell
      let cols = [];
      if ((art.multiblocks || []).length) {
        cols = art.multiblocks.map((mb) => ({
          id: mb.id, title: mb.title, hue: mb.hue || 'sky',
          purpose: mb.core_purpose || '', outcomes: mb.key_outcomes || '',
          span: `L${mb.start_line}–L${mb.end_line}`,
          blocks: (mb.block_ids || []).map((bid) => blockById.get(bid)).filter(Boolean),
        }));
      } else {
        const byCell = new Map();
        for (const b of blocks) {
          if (!byCell.has(b.cell_index)) byCell.set(b.cell_index, []);
          byCell.get(b.cell_index).push(b);
        }
        cols = Array.from(byCell.entries()).map(([ci, list]) => ({
          id: list[0].cell_label || `Cell ${ci}`,
          title: (doc.cells[ci] && doc.cells[ci].title) || `Cell ${ci}`,
          hue: list[0].hue || 'sky',
          purpose: 'Pass 1 functional brackets (Multi-Blocks assemble in Pass 2)',
          outcomes: '',
          span: `L${list[0].start_line}–L${list[list.length - 1].end_line}`,
          blocks: list,
        }));
      }

      const q = search.trim().toLowerCase();

      // Top controls bar
      const filters = h('div.cx-se-filters', null,
        h('button', {
          class: 'cx-se-pill' + (seKind === 'all' ? ' on' : ''),
          onclick: () => { seKind = 'all'; renderBody(); },
        }, `All (${allRels.length})`),
        ...Array.from(kindCounts.entries()).map(([k, cnt]) => h('button', {
          class: 'cx-se-pill' + (seKind === k ? ' on' : ''),
          onclick: () => { seKind = k; renderBody(); },
        }, `${k} (${cnt})`)));

      const rightCtrls = h('div.cx-se-filters', null,
        h('button', {
          class: 'cx-se-pill' + (seQuiet ? ' on' : ''),
          title: 'Show only edges for the hovered block',
          onclick: () => { seQuiet = !seQuiet; renderBody(); },
        }, seQuiet ? 'Hover-only edges' : 'All edges'),
        h('button.cx-se-pill', { onclick: () => { seZoom = Math.max(0.6, +(seZoom - 0.15).toFixed(2)); board.style.transform = `scale(${seZoom})`; } }, '−'),
        h('button.cx-se-pill', { onclick: () => { seZoom = 1; board.style.transform = 'scale(1)'; } }, 'Fit'),
        h('button.cx-se-pill', { onclick: () => { seZoom = Math.min(1.45, +(seZoom + 0.15).toFixed(2)); board.style.transform = `scale(${seZoom})`; } }, '+'));

      wrap.appendChild(h('div.cx-se-bar', null,
        filters,
        h('div.cx-se-hint', null,
          h('span', { style: { color: 'var(--mint)' } }, '← upstream'),
          h('span', { style: { color: 'var(--sky)' } }, '→ downstream'),
          h('span', null, 'Hover: semi-summary · Click: jump to code cell')),
        rightCtrls));

      // Board + SVG layer
      const svg = h('svg.cx-se-svg');
      const board = h('div', {
        class: 'cx-se-board' + (seQuiet ? ' quiet-edges' : ''),
        style: { transform: `scale(${seZoom})` },
      }, svg);
      const stage = h('div.cx-se-stage', { onscroll: () => hideSePop() }, board);
      wrap.appendChild(stage);

      const nodeEls = new Map(); // bid -> button element
      const edgeEls = [];        // { el, r }

      function placePop(x, y, pinned, ...children) {
        hideSePop();
        sePopEl = h('div', { class: 'cx-se-pop' + (pinned ? ' pinned' : '') }, ...children);
        document.body.appendChild(sePopEl);
        const rect = sePopEl.getBoundingClientRect();
        let left = x + 16;
        let top = y + 14;
        if (left + rect.width > innerWidth - 12) left = Math.max(12, x - rect.width - 16);
        if (top + rect.height > innerHeight - 12) top = Math.max(12, innerHeight - rect.height - 12);
        sePopEl.style.left = left + 'px';
        sePopEl.style.top = top + 'px';
      }

      function clearFocus() {
        board.classList.remove('has-hover');
        for (const el of nodeEls.values()) el.classList.remove('hot', 'rel-up', 'rel-dn');
        for (const item of edgeEls) item.el.classList.remove('up', 'dn', 'active-edge');
        hideSePop();
      }

      function focusBlock(b, ev, pinned = false) {
        clearFocus();
        board.classList.add('has-hover');
        const selfEl = nodeEls.get(b.id);
        if (selfEl) selfEl.classList.add('hot');
        const ups = [];
        const dns = [];
        for (const item of edgeEls) {
          if (item.r.to === b.id) {
            item.el.classList.add('up');
            const fr = nodeEls.get(item.r.from);
            if (fr) fr.classList.add('rel-up');
            ups.push(item.r);
          } else if (item.r.from === b.id) {
            item.el.classList.add('dn');
            const to = nodeEls.get(item.r.to);
            if (to) to.classList.add('rel-dn');
            dns.push(item.r);
          }
        }
        const mb = mbById.get(b.multiblock_id);
        const relLines = [];
        for (const r of ups.slice(0, 4)) {
          const fb = blockById.get(r.from);
          relLines.push(h('div', null, h('span', { style: { color: 'var(--mint)' } }, `← ${r.kind} `), h('strong', null, r.from), fb ? ` ${fb.title}` : ''));
        }
        for (const r of dns.slice(0, 4)) {
          const tb = blockById.get(r.to);
          relLines.push(h('div', null, h('span', { style: { color: 'var(--sky)' } }, `→ ${r.kind} `), h('strong', null, r.to), tb ? ` ${tb.title}` : ''));
        }
        const foot = pinned
          ? h('div.cx-se-pop-foot', null,
              h('span', null, `${b.cell_label} · L${b.start_line}–L${b.end_line}`),
              h('button.btn.brand.sm', { onclick: () => jumpToBlock(b.id) }, 'Open code cell →'))
          : h('div.cx-se-pop-foot', null,
              h('span', null, `${b.cell_label} · L${b.start_line}–L${b.end_line}`),
              h('span', null, 'Click to open code cell →'));

        placePop(ev.clientX, ev.clientY, pinned,
          h('div.cx-se-pop-hd', null,
            h('span.cx-pill', { style: { borderColor: hueOf(b.hue), color: hueOf(b.hue) } }, b.id),
            mb ? h('span.cx-pill', null, `${mb.id} · ${mb.title}`) : null),
          h('div.cx-se-pop-title', null, b.title),
          h('p.cx-se-pop-p', null, b.core_purpose || ''),
          b.codebase_role ? h('p.cx-se-pop-p', { style: { color: 'var(--ink)' } }, b.codebase_role) : null,
          b.output_evidence ? h('div', { style: { fontSize: '11.5px', color: 'var(--mint)', marginBottom: '4px' } }, `Output: ${b.output_evidence}`) : null,
          relLines.length ? h('div.cx-se-pop-rels', null, relLines) : null,
          foot);
      }

      function focusEdge(item, ev) {
        clearFocus();
        board.classList.add('has-hover');
        item.el.classList.add('active-edge');
        const fb = blockById.get(item.r.from);
        const tb = blockById.get(item.r.to);
        if (nodeEls.get(item.r.from)) nodeEls.get(item.r.from).classList.add('rel-up');
        if (nodeEls.get(item.r.to)) nodeEls.get(item.r.to).classList.add('rel-dn');
        placePop(ev.clientX, ev.clientY, false,
          h('div.cx-se-pop-hd', null,
            h('span.cx-pill', { style: { color: 'var(--mint)', borderColor: 'var(--mint)' } }, item.r.from),
            h('span.cx-pill', { style: { color: 'var(--lilac)', borderColor: 'var(--lilac)' } }, `— ${item.r.kind} →`),
            h('span.cx-pill', { style: { color: 'var(--sky)', borderColor: 'var(--sky)' } }, item.r.to)),
          h('div.cx-se-pop-title', null, `${fb ? fb.title : item.r.from} → ${tb ? tb.title : item.r.to}`),
          h('p.cx-se-pop-p', null, item.r.why || ''),
          h('div.cx-se-pop-foot', null,
            h('span', null, `${fb ? fb.cell_label : ''} → ${tb ? tb.cell_label : ''}`),
            h('span', null, `Click to jump to ${item.r.to} →`)));
      }

      // Render columns & block nodes
      for (const col of cols) {
        const colHd = h('div.cx-se-col-hd', {
          onmouseenter: (ev) => {
            clearFocus();
            board.classList.add('has-hover');
            const ids = new Set(col.blocks.map((x) => x.id));
            for (const id of ids) if (nodeEls.get(id)) nodeEls.get(id).classList.add('hot');
            for (const item of edgeEls) {
              if (ids.has(item.r.from) && !ids.has(item.r.to)) {
                item.el.classList.add('dn');
                if (nodeEls.get(item.r.to)) nodeEls.get(item.r.to).classList.add('rel-dn');
              } else if (ids.has(item.r.to) && !ids.has(item.r.from)) {
                item.el.classList.add('up');
                if (nodeEls.get(item.r.from)) nodeEls.get(item.r.from).classList.add('rel-up');
              } else if (ids.has(item.r.from) && ids.has(item.r.to)) {
                item.el.classList.add('active-edge');
              }
            }
            placePop(ev.clientX, ev.clientY, false,
              h('div.cx-se-pop-hd', null,
                h('span.cx-pill', { style: { borderColor: hueOf(col.hue), color: hueOf(col.hue) } }, col.id),
                h('span.cx-blk-span', null, `${col.blocks.length} brackets · ${col.span}`)),
              h('div.cx-se-pop-title', null, col.title),
              h('p.cx-se-pop-p', null, col.purpose),
              col.outcomes ? h('div', { style: { fontSize: '11.5px', color: 'var(--mint)' } }, `Outcomes: ${col.outcomes}`) : null);
          },
          onmouseleave: () => clearFocus(),
        },
        h('div.cx-se-col-top', null,
          h('span.cx-pill', { style: { borderColor: hueOf(col.hue), color: hueOf(col.hue) } }, col.id),
          h('span.cx-blk-span', null, `${col.blocks.length} blk · ${col.span}`)),
        h('div.cx-se-col-title', null, col.title),
        col.purpose ? h('div.cx-se-col-sub', null, col.purpose) : null);

        const colEl = h('div.cx-se-col', { style: { '--h': hueOf(col.hue) } }, colHd);

        for (const b of col.blocks) {
          const upN = rels.filter((r) => r.to === b.id).length;
          const dnN = rels.filter((r) => r.from === b.id).length;
          const dimSearch = q && !`${b.id} ${b.title} ${b.core_purpose} ${b.codebase_role}`.toLowerCase().includes(q);
          const node = h('button.cx-se-node', {
            style: { '--h': hueOf(b.hue), opacity: dimSearch ? '0.25' : null },
            onmouseenter: (ev) => focusBlock(b, ev, false),
            onmousemove: (ev) => {
              if (sePopEl && !sePopEl.classList.contains('pinned')) {
                const rect = sePopEl.getBoundingClientRect();
                let left = ev.clientX + 16;
                let top = ev.clientY + 14;
                if (left + rect.width > innerWidth - 12) left = Math.max(12, ev.clientX - rect.width - 16);
                if (top + rect.height > innerHeight - 12) top = Math.max(12, innerHeight - rect.height - 12);
                sePopEl.style.left = left + 'px';
                sePopEl.style.top = top + 'px';
              }
            },
            onmouseleave: () => { if (!sePopEl || !sePopEl.classList.contains('pinned')) clearFocus(); },
            onclick: (ev) => {
              // Touch devices: first tap pins the semi-summary card with "Open code cell ->"; desktop: direct jump!
              if (matchMedia('(pointer: coarse)').matches && (!sePopEl || !sePopEl.classList.contains('pinned'))) {
                ev.stopPropagation();
                focusBlock(b, ev, true);
                return;
              }
              jumpToBlock(b.id);
            },
          },
          h('div.cx-se-node-top', null,
            h('span.cx-pill', { style: { borderColor: hueOf(b.hue), color: hueOf(b.hue) } }, b.id),
            h('span.cx-blk-span', null, b.cell_label)),
          h('div.cx-se-node-t', null, b.title),
          h('div.cx-se-node-m', null,
            h('span', null, `L${b.start_line}–L${b.end_line}`),
            h('span', null, `←${upN} · ${dnN}→`)));
          nodeEls.set(b.id, node);
          colEl.appendChild(node);
        }
        board.appendChild(colEl);
      }

      // Draw SVG curved Bézier relation edges once DOM layout settles
      requestAnimationFrame(() => {
        if (!board.isConnected) return;
        const bw = board.scrollWidth;
        const bh = board.scrollHeight;
        svg.setAttribute('viewBox', `0 0 ${bw} ${bh}`);
        svg.style.width = bw + 'px';
        svg.style.height = bh + 'px';

        // Build arrowhead defs
        const mkMarker = (id, color) => {
          const m = document.createElementNS('http://www.w3.org/2000/svg', 'marker');
          m.setAttribute('id', id);
          m.setAttribute('viewBox', '0 0 10 10');
          m.setAttribute('refX', '8.5');
          m.setAttribute('refY', '5');
          m.setAttribute('markerWidth', '6');
          m.setAttribute('markerHeight', '6');
          m.setAttribute('orient', 'auto-start-reverse');
          const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
          p.setAttribute('d', 'M 0 1.5 L 9 5 L 0 8.5 z');
          p.setAttribute('fill', color);
          m.appendChild(p);
          return m;
        };
        const defs = h('defs', null,
          mkMarker('cx-arr', 'currentColor'),
          mkMarker('cx-arr-up', 'var(--mint)'),
          mkMarker('cx-arr-dn', 'var(--sky)'));
        svg.appendChild(defs);

        const posOf = (el) => {
          let x = 0, y = 0, cur = el;
          while (cur && cur !== board) { x += cur.offsetLeft; y += cur.offsetTop; cur = cur.offsetParent; }
          return { x, y, w: el.offsetWidth, h: el.offsetHeight };
        };

        rels.forEach((r, idx) => {
          const fe = nodeEls.get(r.from);
          const te = nodeEls.get(r.to);
          if (!fe || !te) return;
          const a = posOf(fe);
          const b = posOf(te);
          const sameCol = Math.abs(a.x - b.x) < 20;
          let d = '';
          if (sameCol) {
            const side = idx % 2 === 0 ? 1 : -1;
            const x1 = side > 0 ? a.x + a.w : a.x;
            const y1 = a.y + a.h * 0.5;
            const x2 = side > 0 ? b.x + b.w : b.x;
            const y2 = b.y + b.h * 0.5;
            const bulge = (26 + Math.min(44, Math.abs(y2 - y1) * 0.16)) * side;
            d = `M ${x1} ${y1} C ${x1 + bulge} ${y1}, ${x2 + bulge} ${y2}, ${x2} ${y2}`;
          } else {
            const right = b.x > a.x;
            const x1 = right ? a.x + a.w : a.x;
            const y1 = a.y + a.h * 0.5;
            const x2 = right ? b.x : b.x + b.w;
            const y2 = b.y + b.h * 0.5;
            const dx = Math.max(46, Math.abs(x2 - x1) * 0.42);
            const c1x = right ? x1 + dx : x1 - dx;
            const c2x = right ? x2 - dx : x2 + dx;
            d = `M ${x1} ${y1} C ${c1x} ${y1}, ${c2x} ${y2}, ${x2} ${y2}`;
          }
          const path = h('path.cx-se-edge', {
            d,
            'marker-end': 'url(#cx-arr)',
          });
          const item = { el: path, r };
          path.addEventListener('mouseenter', (ev) => focusEdge(item, ev));
          path.addEventListener('mouseleave', () => clearFocus());
          path.addEventListener('click', () => jumpToBlock(r.to));
          edgeEls.push(item);
          svg.appendChild(path);
        });
      });

      return wrap;
    }

    // --- View C: Code + Tappable LOC Triangles + Dynamic Nested Brackets ---
    function renderCodeSplit() {
      const q = search.trim().toLowerCase();

      // Sidebar: Hierarchy navigator (Multi-Blocks -> Blocks, or Pass-1 blocks while running)
      const side = h('aside.cx-side');
      side.appendChild(h('div.cx-side-h', null, 'Hierarchy · Multi-Blocks → Brackets'));
      const mbs = art.multiblocks || [];
      if (mbs.length) {
        for (const mb of mbs) {
          const isOpen = openMb.has(mb.id);
          const kids = (mb.block_ids || []).map((bid) => blockById.get(bid)).filter(Boolean);
          side.appendChild(h('div.cx-mb-nav', { style: { '--h': hueOf(mb.hue) } },
            h('button.cx-mb-btn', {
              onclick: () => { if (openMb.has(mb.id)) openMb.delete(mb.id); else openMb.add(mb.id); renderBody(); },
            },
            h('span', { style: { color: hueOf(mb.hue), width: '14px', flex: 'none' } }, isOpen ? '▾' : '▸'),
            h('div', null,
              h('div.cx-mb-title', null, `${mb.id} · ${mb.title}`),
              h('div.cx-mb-meta', null, `${kids.length} brackets · L${mb.start_line}–L${mb.end_line}`))),
            isOpen ? h('div.cx-mb-kids', null,
              mb.core_purpose ? h('div.cx-mb-desc', null, mb.core_purpose) : null,
              kids.map((b) => h('button.cx-blk-jump', {
                style: { '--h': hueOf(b.hue) },
                onclick: () => jumpToBlock(b.id),
              }, h('span.cx-bdot'), h('span.cx-bid', null, b.id), h('span.cx-bt', null, b.title)))) : null));
        }
      } else if ((art.blocks || []).length) {
        side.appendChild(h('div.cx-mb-desc', null, 'Pass 1 brackets (Multi-Blocks build in Pass 2):'));
        for (const b of art.blocks) {
          side.appendChild(h('button.cx-blk-jump', {
            style: { '--h': hueOf(b.hue) },
            onclick: () => jumpToBlock(b.id),
          }, h('span.cx-bdot'), h('span.cx-bid', null, b.id), h('span.cx-bt', null, b.title)));
        }
      } else {
        side.appendChild(h('div.cx-mb-desc', null, 'Waiting for Agent 2 (Rachana) Pass 1 brackets…'));
      }

      // Main code stream
      const mainCol = h('div');
      if (art.architecture) {
        mainCol.appendChild(h('div.cx-arch', null,
          h('div.cx-side-h', null, 'Global Architecture · Agent 2 Multi-Pass'),
          h('h3', null, art.architecture.headline || art.title),
          h('p', null, art.architecture.summary || '')));
      }

      const blocksByCell = new Map();
      for (const b of (art.blocks || [])) {
        if (!blocksByCell.has(b.cell_index)) blocksByCell.set(b.cell_index, []);
        blocksByCell.get(b.cell_index).push(b);
      }
      const lex = art.line_explanations || {};

      for (const cell of (doc.cells || [])) {
        const cBlocks = blocksByCell.get(cell.index) || [];
        if (q) {
          const hit = (cell.title || '').toLowerCase().includes(q)
            || cell.lines.some((l) => l.text.toLowerCase().includes(q) || ((lex[String(l.n)] && lex[String(l.n)].detail) || '').toLowerCase().includes(q))
            || cBlocks.some((b) => `${b.title} ${b.core_purpose} ${b.codebase_role}`.toLowerCase().includes(q));
          if (!hit) continue;
        }

        const blockStart = new Map(cBlocks.map((b) => [b.start_line, b]));
        const subStart = new Map();
        for (const b of cBlocks) {
          for (const sb of (b.sub_blocks || [])) subStart.set(sb.start_line, { sb, b });
        }
        const blockForLine = (n) => cBlocks.find((b) => n >= b.start_line && n <= b.end_line);

        const codeArea = h('div.cx-code-area');

        for (const ln of cell.lines) {
          const bStart = blockStart.get(ln.n);
          if (bStart) {
            codeArea.appendChild(renderBlockBanner(bStart, mbById.get(bStart.multiblock_id)));
          }
          const ss = subStart.get(ln.n);
          if (ss) {
            codeArea.appendChild(h('div.cx-sub-strip', { style: { '--h': hueOf(ss.b.hue) } },
              h('strong', null, `${ss.sb.id || ''} ${ss.sb.title}`), ' — ', ss.sb.purpose || ''));
          }

          const blk = blockForLine(ln.n);
          const ex = lex[String(ln.n)];
          const hasText = ln.text.trim().length > 0;
          const match = q && (ln.text.toLowerCase().includes(q) || (ex && ex.detail.toLowerCase().includes(q)));
          codeArea.appendChild(renderLocRow(ln, blk, ex, hasText, match));
        }

        const cellCard = h('article.cx-cell', null,
          h('div.cx-cell-hd', null,
            h('div.cx-cell-left', null,
              h('span.cx-pill', null, cell.label),
              h('span.cx-cell-title', null, cell.title)),
            h('div.cx-cell-right', null,
              h('span.cx-blk-span', null, `L${cell.start_line}–L${cell.end_line} · p.${cell.page_start}`),
              h('button.btn.ghost', {
                style: { padding: '3px 9px', fontSize: '11px' },
                onclick: () => {
                  const anyOpen = cell.lines.some((l) => openLoc.has(l.n));
                  for (const l of cell.lines) {
                    if (anyOpen) openLoc.delete(l.n);
                    else if (lex[String(l.n)]) openLoc.add(l.n);
                  }
                  renderBody();
                },
              }, 'Toggle cell LOC'))),
          codeArea);

        if (cell.output) {
          const outOpen = openOut.has(cell.index);
          const outPre = h('pre.cx-out-pre', { hidden: !outOpen }, cell.output);
          const outBtn = h('button.cx-out-btn', {
            onclick: () => {
              if (openOut.has(cell.index)) openOut.delete(cell.index); else openOut.add(cell.index);
              const nowOpen = openOut.has(cell.index);
              outPre.hidden = !nowOpen;
              outBtn.textContent = `${nowOpen ? '▾' : '▸'} Execution Output (${cell.output_lines} lines)`;
            },
          }, `${outOpen ? '▾' : '▸'} Execution Output (${cell.output_lines} lines)`);
          cellCard.appendChild(h('div.cx-out', null, outBtn, outPre));
        }

        mainCol.appendChild(cellCard);
      }

      return h('div.cx-split', null, side, mainCol);
    }

    function renderBlockBanner(b, mb) {
      const cardHost = h('div');
      const tri = h('span.cx-blk-tri', null, openBlk.has(b.id) ? '▾' : '▸');

      function paintCard() {
        clear(cardHost);
        const isOpen = openBlk.has(b.id);
        tri.textContent = isOpen ? '▾' : '▸';
        if (!isOpen) return;
        const kvs = [];
        if ((b.inputs || []).length) kvs.push(h('div.cx-kv', null, h('div.cx-kv-k', null, 'Inputs'), b.inputs.join(', ')));
        if ((b.outputs || []).length) kvs.push(h('div.cx-kv', null, h('div.cx-kv-k', null, 'Outputs'), b.outputs.join(', ')));
        if (b.output_evidence) kvs.push(h('div.cx-kv', null, h('div.cx-kv-k', null, 'Execution Output Link'), b.output_evidence));

        const relEls = [];
        for (const r of (b.upstream || [])) {
          relEls.push(h('button.cx-rel-pill', { onclick: () => jumpToBlock(r.id) },
            `← ${r.kind} from `, h('strong', null, r.id), ` (${r.title}): ${r.why}`));
        }
        for (const r of (b.downstream || [])) {
          relEls.push(h('button.cx-rel-pill', { onclick: () => jumpToBlock(r.id) },
            `→ ${r.kind} `, h('strong', null, r.id), ` (${r.title}): ${r.why}`));
        }

        cardHost.appendChild(h('div.cx-blk-card', null,
          h('p.cx-blk-p', null, h('strong', null, 'Core Purpose: '), b.core_purpose || ''),
          b.codebase_role ? h('p.cx-blk-p.muted', null, h('strong', null, 'Role in Codebase (Pass 2/3): '), b.codebase_role) : null,
          b.how ? h('p.cx-blk-p.muted', null, h('strong', null, 'Mechanism: '), b.how) : null,
          kvs.length ? h('div.cx-blk-kv-grid', null, kvs) : null,
          relEls.length ? h('div', { style: { marginTop: '8px' } },
            h('div.cx-kv-k', null, 'Cross-Bracket Relationships'),
            h('div.cx-rels', null, relEls)) : null));
      }

      paintCard();
      return h('div.cx-blk-banner', { id: 'cx-blk-' + b.id, style: { '--h': hueOf(b.hue) } },
        h('button.cx-blk-hd', {
          onclick: () => { if (openBlk.has(b.id)) openBlk.delete(b.id); else openBlk.add(b.id); paintCard(); },
        },
        tri,
        h('span.cx-pill', { style: { borderColor: hueOf(b.hue), color: hueOf(b.hue) } }, b.id),
        h('span.cx-blk-name', null, b.title),
        h('span.cx-blk-span', null, `L${b.start_line}–L${b.end_line}`),
        mb ? h('span.cx-pill.cx-blk-mb', null, `${mb.id} · ${mb.title}`) : null),
        cardHost);
    }

    function renderLocRow(ln, blk, ex, hasText, match) {
      const row = h('div', {
        class: 'cx-loc' + (match ? ' match' : ''),
        style: { '--h': blk ? hueOf(blk.hue) : 'transparent' },
      });
      const rail = h('div.cx-loc-rail');
      const num = h('div.cx-loc-num', null, String(ln.n));
      const code = h('div.cx-loc-code', null, ln.text || ' ');

      if (!hasText) {
        row.append(rail, num, h('div'), code);
        return row;
      }

      let drawerEl = null;
      const isOpen = () => openLoc.has(ln.n);
      const triBtn = h('button', {
        class: 'cx-tri' + (isOpen() ? ' open' : '') + (!ex ? ' pending' : ''),
        title: ex ? ex.short : 'Waiting for Agent 1 (Vyakhya)…',
        'aria-expanded': String(isOpen()),
        onclick: () => {
          if (!ex) return;
          if (openLoc.has(ln.n)) openLoc.delete(ln.n); else openLoc.add(ln.n);
          syncLocDrawer();
        },
      }, isOpen() ? '▾' : '▸');

      function syncLocDrawer() {
        const op = isOpen() && !!ex;
        triBtn.textContent = op ? '▾' : '▸';
        triBtn.classList.toggle('open', op);
        triBtn.setAttribute('aria-expanded', String(op));
        if (op && !drawerEl) {
          drawerEl = h('div.cx-loc-drawer', null,
            h('div.cx-loc-sh', null, ex.short || '', h('span.cx-pill', null, ex.role || 'compute')),
            h('div.cx-loc-dt', null, ex.detail || ''));
          row.appendChild(drawerEl);
        } else if (!op && drawerEl) {
          drawerEl.remove();
          drawerEl = null;
        }
      }

      row.append(rail, num, triBtn, code);
      syncLocDrawer();
      return row;
    }

    renderBody();
    el.scrollTop = savedScroll;
    if (activeSearch) {
      searchInput.focus({ preventScroll: true });
      if (selStart != null) try { searchInput.setSelectionRange(selStart, selStart); } catch { /* ignore */ }
    }
  }

  subscribe('codex', () => {
    if (active) scheduleRefresh();
  });
  subscribe('reset', () => {
    if (active) refreshList();
  });

  function setActive(on) {
    active = !!on;
    if (!active) hideSePop();
    if (active) refreshList();
  }

  async function openJob(id) {
    if (!id) return;
    selectedId = id;
    await refreshList();
    await loadJob(id);
  }

  return { el, setActive, openJob };
}
