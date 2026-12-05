// Desk (PROTOCOL.md sections 23 and 24): the drive (files the agents work on, mirrored to a private Hugging Face
// dataset) and desk jobs (agents working on those files for hours: they compute, check and build, and the hub
// re-runs every finding's query before it counts). Left: the drive. Right: a new job, or one job's report,
// findings with their proof, tasks and the files the agents built.
import { h, icon, clear, setText, replace } from './dom.js';
import { get, post, del, api, getToken, enc } from './api.js';
import { renderInto } from './md.js';
import { toast } from './notify.js';
import { fmtBytes, fmtNum, fmtAgo, fmtDur, serverNow, truncate } from './format.js';
import { nav } from './nav.js';
import { listens, startListen, listenUrl, voiceStatus, voiceReady, openVoiceSettings } from './voice.js';

const CHUNK = 4 * 1024 * 1024;  // one request stays far below the tunnel's 100 MB cap
const LENGTHS = [[0.5, '30 min'], [1, '1 h'], [2, '2 h'], [4, '4 h'], [8, '8 h'], [0, 'Until the session ends']];
const VERDICT = { verified: ['Verified', 'mint'], partial: ['Partly', 'sun'], unverified: ['Not verified', 'coral'] };
const KIND_ICON = { table: 'board', doc: 'file', other: 'file' };
const tokenQ = () => `token=${enc(getToken() || '')}`;

async function uploadFile(file, onProgress) {
  let off = 0, last = null;
  if (!file.size) throw new Error('empty file');
  while (off < file.size) {
    const blob = file.slice(off, off + CHUNK);
    const res = await fetch(`/api/drive/upload?name=${enc(file.name)}&offset=${off}&total=${file.size}`, {
      method: 'POST', body: blob, headers: { Authorization: `Bearer ${getToken()}`, 'Content-Type': 'application/octet-stream' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `${res.status}`);
    off += blob.size;
    last = data;
    onProgress(off / file.size);
  }
  return last;
}

function metaOf(f) {
  const bits = [];
  for (const t of f.tables || []) bits.push(`${fmtNum(t.rows)} rows × ${t.cols}${(f.tables.length > 1 && t.sheet) ? ' · ' + t.sheet : ''}`);
  if (f.pages) bits.push(`${f.pages} ${f.pages === 1 ? 'page' : 'pages'}`);
  bits.push(fmtBytes(f.size || 0));
  return bits.slice(0, 3).join(' · ');
}

export function createDesk() {
  let active = false, timer = 0, data = null, openId = null, detail = null, pane = 'report', filter = 'all';
  const uploads = new Map();  // name -> {pct, err}
  const el = h('section.view.desk');
  const scroll = h('div.dk-scroll');
  el.append(scroll);

  // ---------- header
  const head = h('header.dk-head', null,
    h('div.dk-title', null, h('h1', null, 'Desk'),
      h('p', null, 'Drop your spreadsheets and documents. The agents work on them for hours: they compute, check and build, and every finding carries its proof.')));

  // ---------- the drive
  const fileInput = h('input', { type: 'file', multiple: true, hidden: true, onchange: () => { addFiles(fileInput.files); fileInput.value = ''; } });
  const drop = h('div.dk-drop', { tabindex: 0, role: 'button', 'aria-label': 'Add files',
    onclick: () => fileInput.click(), onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); } },
    ondragover: (e) => { e.preventDefault(); drop.classList.add('over'); },
    ondragleave: () => drop.classList.remove('over'),
    ondrop: (e) => { e.preventDefault(); drop.classList.remove('over'); addFiles(e.dataTransfer.files); } },
    h('div.dk-drop-ic', null, icon('up', 20, 1.8)),
    h('div.dk-drop-t', null, 'Drop files here, or choose'),
    h('div.dk-drop-s', null, 'Excel (a million rows is fine), CSV, PDF, Word, PowerPoint, JSON, Parquet, text'),
    fileInput);
  const cloud = h('div.dk-cloud');
  const fileList = h('div.dk-files');
  const driveCard = h('div.card.dk-drive', null,
    h('div.dk-sec-h', null, h('h2', null, 'Your files'), h('span.dk-sec-n')),
    drop, cloud, fileList);

  async function addFiles(list) {
    for (const f of Array.from(list || [])) {
      uploads.set(f.name, { pct: 0, err: '' });
      paintDrive();
      try {
        await uploadFile(f, (p) => { uploads.get(f.name).pct = p; paintDrive(); });
        uploads.delete(f.name);
        toast(`${f.name} added`, { tone: 'mint', sub: 'loading it for the agents' });
      } catch (e) {
        uploads.get(f.name).err = String(e.message || e);
        toast(`Upload failed: ${f.name}`, { tone: 'coral', sub: String(e.message || e) });
      }
      refresh();
    }
  }

  function paintCloud(sync) {
    clear(cloud);
    if (!sync) return;
    const syncBtn = h('button.btn.sm', { onclick: async () => {
      syncBtn.disabled = true;
      try {
        const r = await post('/api/drive/sync');
        toast(r.sync && r.sync.linked ? `Cloud copy linked: ${r.sync.repo}` : 'Not linked', { tone: r.sync && r.sync.linked ? 'mint' : 'sun',
          sub: r.pulled && r.pulled.length ? `${r.pulled.length} files pulled from the cloud` : (r.sync && r.sync.error) || '' });
      } catch (e) { toast('Sync failed', { tone: 'coral', sub: e.message }); }
      syncBtn.disabled = false; refresh();
    } }, icon('refresh', 13), 'Sync');
    if (sync.linked) {
      cloud.append(h('span.dk-cloud-ok', null, icon('check', 12), 'Cloud copy: ', h('b', null, sync.repo), ' (private Hugging Face dataset)'), syncBtn);
    } else if (sync.has_token) {
      cloud.append(h('span', null, 'Cloud copy ready to link (your Hugging Face token).'), syncBtn);
    } else {
      cloud.append(h('span.dk-cloud-off', null, 'Files stay on this box. For a cloud copy that outlives it, add a Hugging Face token with ', h('b', null, 'write'), ' access (Kaggle secret HF_TOKEN, or your profile).'));
    }
    if (sync.error) cloud.append(h('div.dk-cloud-err', null, sync.error));
  }

  function fileRow(f) {
    const busy = f.status === 'new' || f.status === 'ingesting';
    const state = busy ? h('span.dk-st.busy', null, h('i'), 'loading') : f.status === 'failed' ? h('span.dk-st.bad', { title: f.error }, 'failed') : null;
    return h('div.dk-file', { class: f.status === 'failed' ? 'failed' : '' },
      h('span.dk-file-ic', { class: f.kind }, icon(KIND_ICON[f.kind] || 'file', 15, 1.7)),
      h('div.dk-file-b', null,
        h('div.dk-file-n', { title: f.name }, f.name),
        h('div.dk-file-m', null, f.status === 'failed' ? truncate(f.error || 'could not read it', 90) : metaOf(f),
          f.source === 'kaggle' ? h('span.dk-tag', null, 'Kaggle input') : null,
          f.synced ? h('span.dk-tag.ok', { title: 'Saved in your cloud copy' }, 'cloud') : null)),
      state,
      h('div.dk-file-a', null,
        (f.tables || []).length ? h('button.btn.ghost.sm.icon', { title: 'Preview rows', 'aria-label': 'Preview', onclick: () => preview(f) }, icon('eye', 14)) : null,
        h('a.btn.ghost.sm.icon', { title: 'Download', 'aria-label': 'Download', href: `/api/drive/file/${enc(f.name)}?${tokenQ()}` }, icon('down', 14)),
        f.source !== 'kaggle' ? h('button.btn.ghost.sm.icon.danger', { title: 'Remove', 'aria-label': 'Remove', onclick: async () => {
          if (!confirm(`Remove ${f.name} from the drive${f.synced ? ' and its cloud copy' : ''}?`)) return;
          try { await del(`/api/drive/file/${enc(f.name)}`); refresh(); } catch (e) { toast('Could not remove', { tone: 'coral', sub: e.message }); }
        } }, icon('trash', 14)) : null));
  }

  function paintDrive() {
    if (!data) return;
    const files = data.drive.files || [];
    setText(driveCard.querySelector('.dk-sec-n'), files.length ? `${files.length} · ${fmtBytes(data.drive.bytes || 0)}` : '');
    paintCloud(data.drive.sync);
    const rows = [];
    for (const [name, u] of uploads) {
      rows.push(h('div.dk-file.up', null, h('span.dk-file-ic', null, icon('up', 15)),
        h('div.dk-file-b', null, h('div.dk-file-n', null, name),
          u.err ? h('div.dk-file-m.bad', null, u.err) : h('div.dk-bar', null, h('i', { style: { width: `${Math.round(u.pct * 100)}%` } })))));
    }
    for (const f of files) rows.push(fileRow(f));
    if (!rows.length) rows.push(h('div.dk-empty', null, 'No files yet.'));
    replace(fileList, ...rows);
  }

  async function preview(f) {
    const t = (f.tables || [])[0];
    if (!t) return;
    const close = () => { overlay.remove(); modal.remove(); };
    const body = h('div.dk-prev-b', null, h('div.dk-empty', null, 'Loading…'));
    const tabs = (f.tables || []).length > 1 ? h('div.seg.dk-prev-tabs', null, f.tables.map((x) => h('button', { 'aria-pressed': String(x === t), onclick: (e) => {
      for (const b of e.target.parentNode.querySelectorAll('button')) b.setAttribute('aria-pressed', String(b === e.target));
      load(x);
    } }, x.sheet || x.name))) : null;
    const overlay = h('div.overlay', { onclick: close });
    const modal = h('div.modal.dk-prev', { role: 'dialog', 'aria-label': 'Preview' },
      h('div.modal-head', null, h('div.modal-title', null, f.name), h('button.btn.ghost.icon', { 'aria-label': 'Close', onclick: close }, icon('x', 16))),
      tabs, body);
    document.body.append(overlay, modal);
    async function load(tb) {
      replace(body, h('div.dk-empty', null, 'Loading…'));
      try {
        const r = await get(`/api/drive/table/${enc(tb.name)}?limit=60`);
        replace(body, h('div.dk-prev-n', null, `table `, h('code', null, tb.name), ` · ${fmtNum(tb.rows)} rows · showing ${r.rows.length}`), resultTable(r, 'dk-prev-t'));
      } catch (e) { replace(body, h('div.dk-empty', null, e.message)); }
    }
    load(t);
  }

  // ---------- jobs
  const right = h('div.dk-right');
  const compSlot = h('div.dk-comp-slot');
  const jobsHead = h('div.dk-sec-h.dk-jobs-h', null, h('h2', null, 'Jobs'));
  const jobsSlot = h('div.dk-jobs');
  let draftGoal = '', draftHours = 1, draftWorkers = 3, lastReadyKey = '';
  let draftNote = '', lastJobSig = '';

  function composer() {
    const ready = (data && data.drive.files || []).filter((f) => f.status === 'ready');
    const picked = new Set(ready.map((f) => f.name));
    const goal = h('textarea.textarea.dk-goal', {
      rows: 3,
      placeholder: 'What should the agents get out of these files?  e.g. "Find where we lose money or break the expense policy, and what to fix first."  Leave it empty and they decide what matters.',
      oninput: () => { draftGoal = goal.value; },
    });
    goal.value = draftGoal;
    const chips = h('div.dk-chips', null, ready.map((f) => {
      const b = h('button.dk-chip', { 'aria-pressed': 'true', title: f.name, onclick: () => {
        if (picked.has(f.name)) picked.delete(f.name); else picked.add(f.name);
        b.setAttribute('aria-pressed', String(picked.has(f.name)));
      } }, icon(KIND_ICON[f.kind] || 'file', 12), truncate(f.name, 34));
      return b;
    }));
    const seg = (items, cur, set) => {
      const s = h('div.seg', null, items.map(([v, label]) => h('button', { 'aria-pressed': String(v === cur), onclick: (e) => {
        for (const b of s.querySelectorAll('button')) b.setAttribute('aria-pressed', String(b === e.currentTarget));
        set(v);
      } }, label)));
      return s;
    };
    const start = h('button.btn.brand.dk-start', { onclick: async () => {
      if (!picked.size) { toast('Pick at least one file', { tone: 'sun' }); return; }
      start.disabled = true;
      try {
        const j = await post('/api/desk/jobs', { goal: goal.value.trim(), files: [...picked], hours: draftHours, workers: draftWorkers });
        draftGoal = '';
        toast('The desk is at work', { tone: 'mint', sub: j.title });
        openJob(j.id);
      } catch (e) { toast('Could not start', { tone: 'coral', sub: e.message }); }
      start.disabled = false;
    } }, icon('play', 13), 'Start working');
    return h('div.card.dk-new', null,
      h('div.dk-sec-h', null, h('h2', null, 'New job')),
      ready.length ? null : h('div.dk-hint', null, 'Add a file first: it appears here once it is loaded.'),
      goal,
      ready.length ? h('div.dk-field', null, h('label', null, 'Files'), chips) : null,
      h('div.dk-field.row', null,
        h('div', null, h('label', null, 'How long'), seg(LENGTHS, draftHours, (v) => { draftHours = v; })),
        h('div', null, h('label', null, 'Agents'), seg([[1, '1'], [2, '2'], [3, '3'], [4, '4']], draftWorkers, (v) => { draftWorkers = v; }))),
      h('div.dk-new-foot', null, h('span.dk-hint', null, 'They plan tasks, run SQL and Python, build files under out/, and the hub re-checks every number.'), start));
  }

  function jobCard(j) {
    const s = j.stats || {};
    return h('button.card.dk-job', { type: 'button', onclick: () => openJob(j.id) },
      h('div.dk-job-top', null, statusPill(j), h('span.dk-job-when', null, fmtAgo(j.created))),
      h('div.dk-job-t', null, j.title),
      h('div.dk-job-s', null, `${s.verified || 0} verified of ${s.findings || 0} findings · ${s.done || 0}/${s.tasks || 0} tasks · ${s.artifacts || 0} files`));
  }

  function statusPill(j) {
    const live = j.status === 'running' || j.status === 'finishing';
    return h('span.dk-pill', { class: j.status }, live ? h('i') : null, live ? (j.phase || j.status) : j.status);
  }

  function paintRight() {
    if (openId) { paintJob(); return; }
    const jobs = (data && data.jobs) || [];
    const readyKey = ((data && data.drive && data.drive.files) || []).filter((f) => f.status === 'ready').map((f) => f.name).join('|');
    if (right.firstChild !== compSlot) replace(right, compSlot, jobsHead, jobsSlot);
    if (!compSlot.firstChild || (readyKey !== lastReadyKey && !compSlot.contains(document.activeElement))) {
      lastReadyKey = readyKey;
      replace(compSlot, composer());
    }
    jobsHead.hidden = !jobs.length;
    replace(jobsSlot, jobs.map(jobCard));
  }

  // ---------- one job
  const jobEl = h('div.dk-jobview');

  function paintJob(force = false) {
    if (!detail || detail.job.id !== openId) { replace(right, h('div.dk-empty', null, 'Loading…')); return; }
    const sig = JSON.stringify([pane, filter, detail.job.status, detail.job.phase, detail.job.wave, detail.job.next, detail.job.error,
      detail.job.stats, (detail.report || '').length, (detail.findings || []).length, (detail.tasks || []).length, (detail.artifacts || []).length]);
    const activeInNote = jobEl.contains(document.activeElement) && document.activeElement && document.activeElement.classList.contains('dk-note');
    if (!force && sig === lastJobSig && right.firstChild === jobEl) return;
    if (!force && activeInNote) return;  // never wipe what the owner is actively typing
    lastJobSig = sig;
    const j = detail.job, s = j.stats || {};
    const live = j.status === 'running' || j.status === 'finishing';
    const left = live && j.ends_at ? Math.max(0, j.ends_at - serverNow()) : 0;
    const note = h('input.input.dk-note', { placeholder: live ? 'Tell the agents something, or ask a question: it becomes their next task' : 'Ask a follow-up: the job resumes for 30 minutes to answer it',
      oninput: () => { draftNote = note.value; },
      onkeydown: async (e) => {
        if (e.key !== 'Enter' || !note.value.trim()) return;
        const text = note.value.trim(); note.value = ''; draftNote = '';
        try { await post(`/api/desk/jobs/${enc(j.id)}/note`, { text }); toast('Sent to the desk', { tone: 'mint' }); load(); } catch (er) { toast('Not sent', { tone: 'coral', sub: er.message }); }
      } });
    note.value = draftNote;
    const actions = live ? [
      j.status === 'running' ? h('button.btn.sm', { onclick: () => stop('finish'), title: 'Start no new tasks; let running ones finish, then write the final report' }, icon('check', 13), 'Finish') : null,
      h('button.btn.sm.danger', { onclick: () => stop('now') }, icon('stop', 12), 'Stop now'),
    ] : [h('button.btn.sm', { onclick: async () => { try { await post(`/api/desk/jobs/${enc(j.id)}/resume`, { hours: 1 }); load(); } catch (e) { toast('Could not resume', { tone: 'coral', sub: e.message }); } } }, icon('play', 12), 'Work 1 h more')];
    const mean = detail.rewards && detail.rewards.mean != null ? Math.round(detail.rewards.mean * 100) : null;
    const tabs = [['report', 'Report'], ['findings', `Findings ${s.findings || 0}`], ['tasks', `Tasks ${s.tasks || 0}`], ['files', `Files ${s.artifacts || 0}`]];
    const seg = h('div.seg.dk-tabs', null, tabs.map(([k, label]) => h('button', { 'aria-pressed': String(k === pane), onclick: () => { pane = k; paintJob(true); } }, label)));
    const body = h('div.dk-pane');
    if (pane === 'report') paintReport(body);
    else if (pane === 'findings') paintFindings(body);
    else if (pane === 'tasks') paintTasks(body);
    else paintFiles(body);
    replace(jobEl,
      h('div.dk-jv-top', null, h('button.btn.ghost.sm', { onclick: () => openJob(null) }, '‹ All jobs'), h('span.spacer'),
        h('a.btn.ghost.sm', { href: `/api/desk/jobs/${enc(j.id)}/export?${tokenQ()}`, title: 'Report, findings with proof, tasks and every built file' }, icon('down', 13), 'Export'),
        ...actions),
      h('div.card.dk-jv-head', null,
        h('div.dk-jv-row', null, statusPill(j), live && left ? h('span.dk-jv-left', null, `${fmtDur(left, true)} left`) : null,
          j.wave ? h('span.dk-jv-left', null, `wave ${j.wave}`) : null),
        h('h2.dk-jv-t', null, j.title),
        j.goal && j.goal !== j.title ? h('p.dk-jv-goal', null, j.goal) : null,
        h('div.dk-stats', null,
          stat(s.verified || 0, 'verified', 'mint'), stat(s.partial || 0, 'partly', 'sun'), stat(s.unverified || 0, 'not verified', 'coral'),
          stat(`${s.done || 0}/${s.tasks || 0}`, 'tasks done'), stat(s.artifacts || 0, 'files built'),
          mean != null ? stat(`${mean}%`, 'proof score', null, 'Mean task reward: how much of what the agents claimed the hub could reproduce') : null),
        j.next ? h('div.dk-next', null, h('b', null, 'Now: '), j.next) : null,
        j.error ? h('div.dk-cloud-err', null, j.error) : null,
        note),
      seg, body);
    if (right.firstChild !== jobEl) replace(right, jobEl);
  }

  function stat(v, label, tone, title) {
    return h('div.dk-stat', { class: tone || '', title }, h('b', null, String(v)), h('span', null, label));
  }

  async function stop(how) {
    try { await post(`/api/desk/jobs/${enc(openId)}/stop`, { how }); load(); } catch (e) { toast('Could not stop', { tone: 'coral', sub: e.message }); }
  }

  function paintReport(body) {
    const j = detail.job;
    if (!detail.report) {
      body.append(h('div.card.dk-report', null, h('div.dk-empty', null, j.understanding ? 'The first report comes after the first wave of tasks.' : 'Reading the files and planning the first tasks…'),
        j.understanding ? h('p.dk-und', null, h('b', null, 'What the lead understood: '), j.understanding) : null));
      return;
    }
    const md = h('div.md.dk-md');
    renderInto(md, detail.report);
    body.append(listenBar(j), h('div.card.dk-report', null, md));
  }

  // ---------- Listen: the report as a two-voice conversation. The bar (and its <audio>) lives across repaints,
  // so the 4-second poll never cuts the playback off.
  const bars = new Map();  // job id -> { el, rec, key, audio, checked }
  function listenBar(j) {
    let b = bars.get(j.id);
    if (!b) { b = { el: h('div.card.ls-bar'), rec: null, key: '', audio: null, checked: 0 }; bars.set(j.id, b); paintListen(j, b); }
    const every = b.rec && b.rec.status === 'working' ? 3000 : 30000;
    if (Date.now() - b.checked > every) { b.checked = Date.now(); refreshListen(j, b); }
    return b.el;
  }
  async function refreshListen(j, b) {
    let all = [];
    try { all = await listens(); } catch { /* voice routes absent */ }
    const rec = all.find((r) => r.source === 'desk' && r.ref === j.id) || null;
    const key = rec ? `${rec.id}:${rec.status}:${rec.done_lines}:${rec.step}` : 'none';
    if (key === b.key) return;
    b.key = key; b.rec = rec;
    paintListen(j, b);
  }
  function paintListen(j, b) {
    const rec = b.rec;
    const go = h('button.btn.sm', { onclick: async () => {
      const st = await voiceStatus(true);
      if (!voiceReady(st)) { openVoiceSettings(); return; }
      go.disabled = true;
      try { b.rec = await startListen({ source: 'desk', id: j.id, minutes: 3 }); b.key = ''; b.checked = Date.now(); paintListen(j, b); }
      catch (e) { go.disabled = false; toast('Could not start', { tone: 'coral', sub: e.message }); }
    } }, icon('headphones', 13), rec && rec.status === 'done' ? 'Make a new one' : 'Listen');
    if (rec && rec.status === 'done') {
      if (!b.audio || b.audio.dataset.id !== rec.id) b.audio = h('audio', { controls: true, preload: 'metadata', src: listenUrl(rec.id), dataset: { id: rec.id } });
      replace(b.el, icon('headphones', 16), h('span.ls-t', null, h('b', null, 'Listen. '), `Asha and Dev talk the report through · ${fmtDur(rec.seconds)}`), b.audio, go);
    } else if (rec && rec.status === 'working') {
      replace(b.el, icon('headphones', 16), h('span.ls-t', null, h('b', null, 'Making the audio… '), rec.lines ? `voicing line ${rec.done_lines} of ${rec.lines}` : (rec.step || 'writing the script')));
    } else {
      replace(b.el, icon('headphones', 16), h('span.ls-t', null, h('b', null, 'Listen to this report. '), 'Two voices talk it through in about 3 minutes.'),
        rec && rec.status === 'failed' ? h('span.ls-t.dk-cloud-err', null, rec.error) : null, h('span.spacer'), go);
    }
  }

  function paintFindings(body) {
    const fs = (detail.findings || []).slice().reverse();
    const counts = { all: fs.length, verified: fs.filter((f) => (f.check || {}).verdict === 'verified').length };
    counts.look = fs.length - counts.verified;
    const fseg = h('div.seg.dk-fseg', null, [['all', `All ${counts.all}`], ['verified', `Verified ${counts.verified}`], ['look', `Needs a look ${counts.look}`]]
      .map(([k, l]) => h('button', { 'aria-pressed': String(k === filter), onclick: () => { filter = k; paintJob(); } }, l)));
    const shown = fs.filter((f) => filter === 'all' || (filter === 'verified') === ((f.check || {}).verdict === 'verified'));
    body.append(fseg, shown.length ? h('div.dk-fs', null, shown.map(findingCard)) : h('div.dk-empty', null, 'No findings here yet.'));
  }

  function findingCard(f) {
    const c = f.check || {};
    const [vl, vt] = VERDICT[c.verdict] || ['Checking', ''];
    const sqlEv = (f.evidence || []).filter((e) => e.kind === 'sql');
    const other = (f.evidence || []).filter((e) => e.kind !== 'sql');
    const task = (detail.tasks || []).find((t) => t.id === f.task);
    const who = f.by === 'hub' ? 'the hub' : f.by === 'mock' ? 'demo worker' : task ? task.id : '';
    const ev = h('details.dk-ev', null, h('summary', null, sqlEv.length ? 'Proof: the query and its result' : 'Proof'),
      sqlEv.map((e) => h('div.dk-ev-q', null, h('pre.dk-sql', null, e.query), resultTable(e.result || {}, 'dk-res'))),
      other.map((e) => e.kind === 'file'
        ? h('div.dk-ev-f', null, icon('file', 13), h('a', { href: `/api/desk/jobs/${enc(openId)}/file?path=${enc(e.rel || '')}&${tokenQ()}` }, e.rel || e.path), ` · ${fmtBytes(e.bytes || 0)}`)
        : h('div.dk-ev-f', null, icon('file', 13), `${e.file} p.${e.page}`, e.quote ? h('q', null, e.quote) : null)),
      c.notes && c.notes.length ? h('ul.dk-notes', null, c.notes.map((n) => h('li', null, n))) : null);
    return h('article.card.dk-f', { class: `v-${c.verdict || 'checking'}` },
      h('div.dk-f-top', null,
        h('span.dk-v', { class: vt }, c.verdict === 'verified' ? icon('check', 11, 2.2) : null, vl, c.score != null ? h('em', null, ` ${Math.round(c.score * 100)}%`) : null),
        h('span.dk-k', null, f.kind), f.impact === 'high' ? h('span.dk-k.hi', null, 'high impact') : null,
        h('span.spacer'), h('span.dk-f-who', null, who), h('code.dk-f-id', null, f.id)),
      h('h3.dk-f-h', null, f.headline),
      h('p.dk-f-c', null, f.claim),
      ev);
  }

  function paintTasks(body) {
    const order = { doing: 0, todo: 1, done: 2, failed: 3, skipped: 4 };
    const ts = (detail.tasks || []).slice().sort((a, b) => (order[a.status] - order[b.status]) || (a.priority - b.priority));
    body.append(h('div.dk-tasks', null, ts.map((t) => {
      const score = t.score != null ? Math.round(t.score * 100) : null;
      return h('div.card.dk-t', { class: t.status },
        h('span.dk-t-st', { class: t.status }, t.status === 'doing' ? h('i') : null, t.status),
        h('div.dk-t-b', null,
          h('div.dk-t-n', null, h('code', null, t.id), ' ', t.title),
          h('div.dk-t-m', null, [t.kind, t.origin === 'note' ? 'your note' : null, t.tries > 1 ? `try ${t.tries}` : null,
            t.findings && t.findings.length ? `${t.findings.length} finding${t.findings.length > 1 ? 's' : ''}` : null].filter(Boolean).join(' · ')),
          t.status === 'done' && t.result ? h('details.dk-t-r', null, h('summary', null, 'What the agent said'), h('p', null, truncate(t.result, 1400))) : null),
        score != null ? h('div.dk-score', { title: 'Task reward: how much of its proof held up' }, h('i', { style: { width: `${score}%` } }), h('span', null, `${score}%`)) : null,
        t.mission_id ? h('button.btn.ghost.sm', { title: 'Watch this agent', onclick: () => nav.watchMission(t.mission_id) }, 'Watch') : null);
    })));
  }

  function paintFiles(body) {
    const fs = detail.artifacts || [];
    if (!fs.length) { body.append(h('div.dk-empty', null, 'The agents have not built a file yet. Files they save under out/ appear here.')); return; }
    body.append(h('div.card.dk-arts', null, fs.map((a) => h('a.dk-art', { href: `/api/desk/jobs/${enc(openId)}/file?path=${enc(a.path)}&${tokenQ()}` },
      icon('file', 15), h('span.dk-art-n', null, a.path.replace(/^out\//, '')), h('span.dk-art-m', null, `${fmtBytes(a.bytes)} · ${fmtAgo(a.mtime)}`), icon('down', 14)))));
  }

  function resultTable(r, cls) {
    if (r.error) return h('div.dk-cloud-err', null, r.error);
    const cols = r.columns || [];
    if (!cols.length) return h('div.dk-empty', null, 'no rows');
    const cell = (v) => (v == null ? '' : typeof v === 'number' ? (Number.isInteger(v) ? fmtNum(v) : v.toLocaleString(undefined, { maximumFractionDigits: 4 })) : truncate(String(v), 60));
    return h('div', { class: 'dk-tw ' + cls }, h('table', null,
      h('thead', null, h('tr', null, cols.map((c) => h('th', null, c)))),
      h('tbody', null, (r.rows || []).map((row) => h('tr', null, row.map((v) => h('td', { class: typeof v === 'number' ? 'n' : '' }, cell(v))))))),
      r.total > (r.rows || []).length ? h('div.dk-tw-more', null, `${fmtNum(r.total)} rows in all`) : null);
  }

  // ---------- data
  function openJob(id) {
    openId = id; detail = null; pane = 'report'; filter = 'all'; lastJobSig = ''; draftNote = '';
    const want = id ? `#/desk/${id}` : '#/desk';
    if (location.hash !== want) history.replaceState(null, '', want);
    paintRight();
    load();
  }

  async function load() {
    clearTimeout(timer);
    try {
      data = await get('/api/desk');
      if (openId) detail = await get(`/api/desk/jobs/${enc(openId)}`);
      paintDrive();
      paintRight();
    } catch (e) {
      if (e.status === 404 && openId) { openId = null; paintRight(); }
    }
    if (active) timer = setTimeout(load, document.hidden ? 15000 : 4000);
  }
  const refresh = () => load();

  scroll.append(head, h('div.dk-grid', null, driveCard, right));
  return {
    el,
    setActive(on) {
      active = on;
      if (on) {
        const m = location.hash.match(/^#\/desk\/(dj_[A-Za-z0-9]+)/);
        if (m && m[1] !== openId) { openJob(m[1]); return; }
        load();
      } else clearTimeout(timer);
    },
  };
}
