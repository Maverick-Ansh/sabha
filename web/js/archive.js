// Global collapsible Past-Work Archive sidebar: one-tap load of past Code Codex artifacts
// (including HF Cloud archive across Kaggle sessions), Research reports, Desk jobs, and Cloud Drive PDFs.

import { h, icon, clear } from './dom.js';
import { get, post } from './api.js';
import { subscribe } from './store.js';
import { nav } from './nav.js';

export function createArchive({ onCount } = {}) {
  let open = false;
  let syncing = false;
  let filter = '';
  let data = { codex: [], research: [], desk: [], drive: [], cloud: {} };

  const scrim = h('div.ar-scrim', { onclick: () => setOpen(false) });
  const syncBtn = h('button.btn.ghost.sm', { title: 'Sync cloud archive', onclick: () => doSync() }, icon('refresh', 13), 'Sync');
  const closeBtn = h('button.btn.ghost.sm.icon', { title: 'Collapse sidebar', onclick: () => setOpen(false) }, icon('x', 14));
  const cloudDot = h('span.ar-cloud-dot');
  const cloudText = h('span', null, 'Checking cloud archive…');
  const cloudBar = h('div.ar-cloud', null, cloudDot, cloudText);

  const searchIn = h('input.ar-search', {
    placeholder: 'Filter past work…',
    oninput: (e) => { filter = e.target.value; paint(); },
  });
  const body = h('div.ar-body');

  const drawer = h('aside.ar-drawer', { 'aria-label': 'Past work archive' },
    h('div.ar-head', null,
      h('span.ar-title', null, 'Past Work'),
      h('div.ar-head-acts', null, syncBtn, closeBtn)),
    cloudBar,
    h('div.ar-search-wrap', null, searchIn),
    body);

  function setOpen(next) {
    open = !!next;
    drawer.classList.toggle('open', open);
    scrim.classList.toggle('open', open);
    try { localStorage.setItem('sabha.archive.open', open ? '1' : '0'); } catch { /* ignore */ }
    if (open) refresh();
    window.dispatchEvent(new CustomEvent('sabha-archive-toggle', { detail: { open } }));
  }

  function toggle() { setOpen(!open); }

  async function refresh() {
    try {
      data = await get('/api/archive');
    } catch {
      // Fallback for a running hub started before /api/archive existed: aggregate existing endpoints live!
      const [cx, dk, lb, dr] = await Promise.all([
        get('/api/codex').catch(() => ({ jobs: [], cloud: {} })),
        get('/api/desk').catch(() => ({ jobs: [] })),
        get('/api/library').catch(() => ({ reports: [] })),
        get('/api/drive').catch(() => ({ files: [], sync: {} })),
      ]);
      data = {
        codex: cx.jobs || [],
        desk: dk.jobs || [],
        research: lb.reports || [],
        drive: (dr.files || []).filter((f) => /\.(pdf|ipynb|py|js|ts|md)$/i.test(f.name || '')).slice(0, 30),
        cloud: cx.cloud || dr.sync || {},
      };
    }
    paint();
  }

  async function doSync() {
    if (syncing) return;
    syncing = true;
    syncBtn.disabled = true;
    try {
      try {
        data = await post('/api/archive/sync');
      } catch {
        await post('/api/drive/sync').catch(() => {});
        await refresh();
      }
      paint();
    } finally {
      syncing = false;
      syncBtn.disabled = false;
    }
  }

  function totalCount() {
    return (data.codex || []).length + (data.research || []).length + (data.desk || []).length;
  }

  function paint() {
    const cl = data.cloud || {};
    cloudDot.classList.toggle('on', !!(cl.linked || cl.repo));
    cloudText.textContent = cl.repo
      ? `HF Cloud · ${cl.repo}`
      : cl.has_token
        ? 'HF Cloud ready · tap Sync'
        : 'Local box (add HF_TOKEN for cloud memory)';

    if (onCount) onCount(totalCount());

    const q = filter.trim().toLowerCase();
    const hit = (s) => !q || String(s || '').toLowerCase().includes(q);
    clear(body);

    // 1) Code Codex (on box + cloud)
    const cxItems = (data.codex || []).filter((j) => hit(`${j.title} ${j.id} ${j.status}`));
    const cxSec = h('div.ar-sec', null,
      h('div.ar-sec-h', null, h('span', null, 'Code Codex'), h('span', null, String(cxItems.length))));
    if (!cxItems.length) {
      cxSec.appendChild(h('div.ar-empty', null, 'No Code Codex artifacts yet.'));
    } else {
      for (const j of cxItems) {
        const c = j.counts || {};
        const isRun = j.status === 'running' || j.status === 'queued';
        const cloudOnly = j.in_cloud && !j.on_box;
        const badge = isRun
          ? h('span.ar-badge.live', null, 'live')
          : cloudOnly
            ? h('span.ar-badge.cloud', null, 'cloud · 1-tap')
            : j.in_cloud
              ? h('span.ar-badge.cloud', null, 'synced')
              : h('span.ar-badge', null, 'on box');
        const dotCls = isRun ? 'running' : j.status === 'done' ? 'done' : j.status === 'failed' ? 'failed' : 'paused';
        cxSec.appendChild(h('button.ar-item', {
          onclick: () => {
            nav.openCodex(j.id);
            if (innerWidth < 920) setOpen(false);
          },
        },
        h('div.ar-item-top', null,
          h('span', { class: 'cx-dot ' + dotCls }),
          h('span.ar-item-name', { title: j.title }, j.title || j.id),
          badge),
        h('div.ar-item-meta', null,
          `${c.lines_done || 0}/${c.lines_total || 0} LOC · ${c.blocks || 0} blk · ${c.multiblocks || 0} MB · ${c.relations || 0} rel`)));
      }
    }
    body.appendChild(cxSec);

    // 2) Research Library
    const rItems = (data.research || []).filter((r) => hit(`${r.title} ${r.question} ${r.lid}`));
    if (rItems.length) {
      const rSec = h('div.ar-sec', null,
        h('div.ar-sec-h', null, h('span', null, 'Research Library'), h('span', null, String(rItems.length))));
      for (const r of rItems.slice(0, 15)) {
        rSec.appendChild(h('button.ar-item', {
          onclick: () => { nav.go('research'); if (innerWidth < 920) setOpen(false); },
        },
        h('div.ar-item-top', null,
          h('span.ar-item-name', { title: r.title }, r.title || r.lid),
          h('span.ar-badge' + (r.in_github ? '.cloud' : ''), null, r.in_github ? 'github' : 'box')),
        h('div.ar-item-meta', null, `${r.papers || 0} papers · ${r.waves || 0} waves`)));
      }
      body.appendChild(rSec);
    }

    // 3) Desk Jobs
    const dItems = (data.desk || []).filter((d) => hit(`${d.goal} ${d.id} ${d.status}`));
    if (dItems.length) {
      const dSec = h('div.ar-sec', null,
        h('div.ar-sec-h', null, h('span', null, 'Desk Jobs'), h('span', null, String(dItems.length))));
      for (const d of dItems.slice(0, 15)) {
        dSec.appendChild(h('button.ar-item', {
          onclick: () => { nav.go('desk'); if (innerWidth < 920) setOpen(false); },
        },
        h('div.ar-item-top', null,
          h('span.ar-item-name', { title: d.goal }, d.goal || d.id),
          h('span.ar-badge' + (d.status === 'running' ? '.live' : ''), null, d.status || '')),
        h('div.ar-item-meta', null, `${(d.counts && d.counts.findings) || 0} findings`)));
      }
      body.appendChild(dSec);
    }

    // 4) Cloud Drive PDFs / Notebooks (1-tap launch into Code Codex!)
    const fItems = (data.drive || []).filter((f) => hit(f.name));
    if (fItems.length) {
      const fSec = h('div.ar-sec', null,
        h('div.ar-sec-h', null, h('span', null, 'Drive PDFs & Code (1-tap dissect)'), h('span', null, String(fItems.length))));
      for (const f of fItems.slice(0, 15)) {
        fSec.appendChild(h('button.ar-item', {
          onclick: async () => {
            try {
              const job = await post('/api/codex', { drive_file: f.name, title: f.name });
              nav.openCodex(job.id);
              if (innerWidth < 920) setOpen(false);
            } catch (e) {
              alert('Could not start Codex from Drive file: ' + (e.message || e));
            }
          },
        },
        h('div.ar-item-top', null,
          icon('file', 13),
          h('span.ar-item-name', { title: f.name }, f.name),
          h('span.ar-badge.cloud', null, 'dissect')),
        h('div.ar-item-meta', null, `${((f.size || 0) / (1024 * 1024)).toFixed(2)} MB`)));
      }
      body.appendChild(fSec);
    }
  }

  subscribe('reset', () => refresh());
  subscribe('codex', () => { if (open) refresh(); else refresh(); });

  return { drawer, scrim, toggle, setOpen, refresh, isOpen: () => open };
}
