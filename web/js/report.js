// The research report reader: a full-screen document for the report a run writes (PROTOCOL.md section 8).
// Three tabs: Report (REPORT.md: the living report while the run goes, the refined report when it ends), Notebook
// (NOTEBOOK.md: every paper as it was read and every note the model wrote) and Papers (every card, as a shelf).
// Citations like [2505.11893] become chips with the paper's short name; a chip opens a peek with the paper's line,
// its best number and its card. Sections get a table of contents with scroll spy. Download (.md) and Print (PDF).
import { h, icon, clear, setText, append } from './dom.js';
import { get, post, enc } from './api.js';
import { exchangePanel } from './exchanges.js';
import { renderInto } from './md.js';
import { fmtAgo } from './format.js';
import { toast } from './notify.js';
import { keepReport } from './library.js';

const POLL_MS = 30000;
const CITE = /\[(\d{4}\.\d{4,5})(?:v\d+)?\]|\[unverified citation removed\]/g;
const CITE_ONE = new RegExp(CITE.source);
const reduced = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
const narrow = () => matchMedia('(max-width: 859px)').matches;
const slug = (s, used) => {
  let b = String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'part';
  let k = b, n = 2;
  while (used.has(k)) k = `${b}-${n++}`;
  used.add(k);
  return k;
};
// "RLAP: A Reinforcement ..." -> "RLAP"; "UniZero: Generalized ..." -> "UniZero"; else the first words
const STOP = new Set(['a', 'an', 'the', 'of', 'for', 'with', 'in', 'on', 'to', 'and', 'or', 'by', 'from', 'via', 'at', 'as', 'is', 'do', 'does']);
function shortName(title, aid) {
  const t = String(title || '').trim();
  if (!t) return aid;
  const c = t.split(/:\s*/)[0].trim();
  if (c.length <= 22 && c !== t && c) return c;
  const w = t.split(/\s+/).slice(0, 4);
  while (w.length > 1 && STOP.has(w[w.length - 1].toLowerCase())) w.pop();
  const s = w.join(' ');
  return s.length > 30 ? s.slice(0, 29) + '…' : s;
}
const SECTION_KIND = [
  [/^the answer/i, 'answer'], [/^key findings/i, 'findings'], [/^how the papers compare|^papers so far/i, 'compare'],
  [/^experiments/i, 'exps'], [/^what is still open|^where we stand/i, 'open'], [/^how the run went/i, 'run'],
  [/^the papers/i, 'dossier'], [/^wave log/i, 'waves'], [/^from the lab notebook/i, 'notes'], [/^synthesis/i, 'synth'],
];

// Added to the inlined app styles in a saved page or a PDF: the document scrolls like a page, prints on every page.
const STANDALONE_CSS = `
html, body { height: auto !important; overflow: visible !important; }
body.rp-standalone { background: var(--paper); color: var(--ink); }
.rp-standalone .rp { position: relative !important; inset: auto !important; opacity: 1 !important; transform: none !important; display: block !important; min-height: 100vh; z-index: auto; }
.rp-standalone .rp-scroll { overflow: visible !important; }
.rp-standalone .rp-article, .rp-standalone .rp-tile { animation: none !important; }
.rp-standalone a.rp-cite { text-decoration: none; }
.rp-standalone .rp-tile { cursor: default; }
.rp-saved { margin: 28px 0 0; font-size: 12px; color: var(--ink-3); }
html { scroll-behavior: smooth; }
@media print {
  @page { size: A4; margin: 14mm 0; }
  html, body { background: var(--paper) !important; -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }
  * { backdrop-filter: none !important; -webkit-backdrop-filter: none !important; animation: none !important; }
  .rp-toc { display: none !important; }
  .rp-title { background: none !important; -webkit-text-fill-color: var(--ink) !important; color: var(--ink) !important; }
  .rp-fn, .rp-sec[data-kind="findings"] > ol > li::before { background: none !important; -webkit-text-fill-color: var(--lilac-deep) !important; color: var(--lilac-deep) !important; }
  .rp-layout { display: block !important; }
  .rp-wrap { padding: 0 16mm !important; max-width: none !important; }
  .rp-article { padding-top: 0 !important; }
  .rp::before { height: 260px; }
  .rp-md.nb .rp-sec > h2 { position: static !important; }
  .rp-ptools { position: static !important; }
  .rp-tablewrap { overflow: visible !important; }
  .rp-finding, .rp-exp, .rp-entry, .rp-tile, .rp-wave-d, .rp-conf, .rp-q, .rp-md blockquote, .rp-md tr, .rp-best { break-inside: avoid; }
  .rp-md h2, .rp-md h3, .rp-md h4 { break-after: avoid; }
  .rp-grid { grid-template-columns: repeat(2, minmax(0, 1fr)) !important; }
}`;

let current = null;
export function closeReport() { if (current) current.close(); }

// opts: { wanted: mission id or '', overview: () => latest /api/research data or null }
export function openReport(opts = {}) {
  closeReport();
  const wanted = opts.wanted || '';
  const mq = wanted ? '&mission=' + enc(wanted) : '';
  const st = { tab: 'report', docs: {}, papers: new Map(), tracks: [], timer: 0, spy: null, refineTimer: 0, filter: { q: '', track: '' } };
  const ov = () => (opts.overview && opts.overview()) || null;

  // ---------- frame ----------
  const tabBtns = [['report', 'Report'], ['notebook', 'Notebook'], ['papers', 'Papers'], ['talk', 'Conversations']].map(([k, label]) =>
    h('button', { role: 'tab', 'aria-selected': 'false', 'data-tab': k, onclick: () => show(k) }, label));
  const tabs = h('div.rp-tabs', { role: 'tablist', 'aria-label': 'Report parts' }, tabBtns);
  const guideBtn = h('button.btn.sm.brand.rp-guide-btn', { title: 'Let the Sabha agent walk you automatically through the most important parts of this report', onclick: () => startGuide() }, icon('spark', 14), h('span', null, 'Guide me'));
  const refineBtn = h('button.btn.sm.rp-refine', { hidden: true, onclick: () => refine() }, icon('spark', 14), h('span', null, 'Refine'));
  const dlBtn = h('button.btn.sm.ghost', { title: 'Download this page as markdown', onclick: () => download() }, icon('down', 14), h('span.rp-hide-s', null, '.md'));
  const pageBtn = h('button.btn.sm.ghost', { title: 'Save the page as one .html file that looks exactly like this (opens in any browser, offline)', onclick: () => savePage() }, icon('layers', 14), h('span.rp-hide-s', null, 'Page'));
  const printBtn = h('button.btn.sm.ghost', { title: 'Save as PDF: every page, in this look (choose "Save as PDF" in the print dialog)', onclick: () => print() }, icon('file', 14), h('span.rp-hide-s', null, 'PDF'));
  const keptEl = h('span.rp-kept', { hidden: true });
  const closeBtn = h('button.btn.ghost.icon', { title: 'Close (Esc)', 'aria-label': 'Close the report', onclick: () => api.close() }, icon('x', 18));
  const barTitle = h('div.rp-bar-title.ellipsis');
  const bar = h('header.rp-bar', null, closeBtn, barTitle, tabs, h('div.rp-bar-act', null, keptEl, guideBtn, refineBtn, dlBtn, pageBtn, printBtn));
  const scroll = h('div.rp-scroll');
  const peekEl = h('div.rp-peek', { hidden: true, role: 'dialog', 'aria-label': 'Paper' });
  const guideEl = h('aside.rp-guide', { hidden: true, role: 'region', 'aria-label': 'Agent report guide' });
  const root = h('div.rp', { role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Research report' }, bar, scroll, peekEl, guideEl);
  document.body.appendChild(root);
  document.documentElement.classList.add('rp-open');
  void root.offsetWidth;
  root.classList.add('open');

  const onKey = (e) => {
    if (e.key === 'Escape') {
      if (!peekEl.hidden) { hidePeek(); return; }
      if (guide.open) { stopGuide(); return; }
      api.close();
      return;
    }
    if (!guide.open || e.target.closest('input, textarea, select')) return;
    if (e.key === 'ArrowRight') { e.preventDefault(); stepGuide(1); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); stepGuide(-1); }
    else if (e.key === ' ') { e.preventDefault(); toggleGuidePlay(); }
  };
  addEventListener('keydown', onKey);
  const onDocClick = (e) => { if (!peekEl.hidden && !peekEl.contains(e.target) && !e.target.closest('.rp-cite')) hidePeek(); };
  document.addEventListener('pointerdown', onDocClick, true);
  scroll.addEventListener('scroll', () => { if (!peekEl.hidden && !peekEl.classList.contains('wide') && !narrow()) hidePeek(); }, { passive: true });

  // ---------- data ----------
  async function loadDoc(kind) {
    const r = await get(`/api/research/doc?kind=${kind}${mq}`);
    return { md: r.md || '', mtime: r.mtime || 0 };
  }
  async function loadPapers() {
    try {
      const r = await get(`/api/research/papers${wanted ? '?mission=' + enc(wanted) : ''}`);
      st.tracks = r.tracks || [];
      st.papers = new Map((r.papers || []).map((p) => [p.id, p]));
    } catch { /* an older hub: chips fall back to ids */ }
  }
  const trackOf = (tid) => st.tracks.find((t) => t.id === tid) || null;

  // ---------- report & notebook ----------
  function splitHead(src) {
    const lines = src.split('\n');
    let i = 0, title = '';
    while (i < lines.length && !lines[i].trim()) i++;
    if (/^# /.test(lines[i] || '')) title = lines[i++].slice(2).trim();
    const pre = [];
    while (i < lines.length && !/^## /.test(lines[i])) pre.push(lines[i++]);
    let meta = '', intro = [];
    for (const l of pre) {
      const mm = l.match(/^_(.*(?:report|pass|notebook|Everything).*)_\s*$/);
      if (mm && !meta) meta = mm[1]; else intro.push(l);
    }
    const introTxt = intro.join('\n').trim();
    const qm = introTxt.match(/^\*\*The question\.\*\*\s*([\s\S]*)$/);
    return { title, meta, question: qm ? qm[1].trim() : '', intro: qm ? '' : introTxt, body: lines.slice(i).join('\n') };
  }

  function hero(head, kind) {
    const o = ov();
    const m = o && o.mission;
    const finished = /finished report/i.test(head.meta);
    const living = !finished && kind === 'report';
    const eyebrow = h('div.rp-eyebrow', null,
      h('span.rp-pill' + (finished ? '.done' : living ? '.live' : ''), null, h('i'), kind === 'notebook' ? 'Lab notebook' : finished ? 'Finished report' : 'Living report'),
      living && m && m.status === 'running' ? h('span.micro.dim', null, 'grows as the agents write') : null);
    const metaBits = / · /.test(head.meta) ? head.meta.split(/\s+·\s+/).filter((x) => x && !/^(finished|living) report$/i.test(x.trim())) : [];
    const sub = !metaBits.length && head.meta ? h('p.rp-sub', null, head.meta) : null;
    const stats = metaBits.length ? h('div.rp-meta', null, metaBits.map((b) => h('span', null, b.replace(/^refined /, 'refined ').replace(/^updated (\S+)/, (_, t) => 'updated ' + (Date.parse(t) ? fmtAgo(Date.parse(t) / 1000) : t))))) : null;
    let q = null;
    if (head.question) {
      const qBody = h('div.md.rp-q-md');
      renderInto(qBody, head.question.replace(/!\[\[[^\]]*\]\]/g, ''));
      const more = h('button.rp-q-more', { onclick: () => { const open = q.classList.toggle('open'); setText(more, open ? 'Show less' : 'Read the whole question'); } }, 'Read the whole question');
      q = h('div.rp-q', null, h('div.micro', null, 'the question'), qBody, more);
      requestAnimationFrame(() => { if (qBody.scrollHeight <= qBody.clientHeight + 4) more.hidden = true; });
    }
    return h('section.rp-hero', null, eyebrow, h('h1.rp-title', null, head.title || (m && m.title) || 'Research report'), sub, stats, q,
      head.intro ? (() => { const d = h('div.md.rp-intro'); renderInto(d, head.intro); return d; })() : null);
  }

  function group(parent, tag, cls, stopTags) {
    const kids = Array.from(parent.children);
    let box = null;
    for (const k of kids) {
      const t = k.tagName;
      if (t === tag) { box = h('div.' + cls); parent.insertBefore(box, k); box.appendChild(k); continue; }
      if (stopTags.includes(t)) { box = null; continue; }
      if (box) box.appendChild(k);
    }
  }

  // A small model writes "1. **finding**" then the evidence as loose paragraphs, so every item is its own list
  // (all numbered 1). Rebuild: one card per finding, numbered in order, its evidence inside it.
  function findings(sec) {
    let n = 0, card = null;
    for (const k of Array.from(sec.children)) {
      if (k.tagName === 'H2') continue;
      if (k.tagName === 'OL' || k.tagName === 'UL') {
        const items = Array.from(k.children).filter((x) => x.tagName === 'LI');
        if (k.tagName === 'UL' && card) { card.appendChild(k); continue; }
        for (const li of items) {
          n += 1;
          card = h('div.rp-finding', null, h('span.rp-fn', { 'aria-hidden': 'true' }, String(n).padStart(2, '0')));
          const head = h('div.rp-fhead');
          while (li.firstChild) head.appendChild(li.firstChild);
          card.appendChild(head);
          sec.insertBefore(card, k);
        }
        k.remove();
        continue;
      }
      if (card) card.appendChild(k);
    }
  }

  function citeChips(el) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => (n.parentElement.closest('code, pre, a, .rp-cite') ? NodeFilter.FILTER_REJECT : CITE_ONE.test(n.data) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP),
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    const seen = new Map();  // block element -> paper ids already chipped in it
    for (const n of nodes) {
      const block = n.parentElement.closest('p, li, td, th, h1, h2, h3, h4, blockquote') || el;
      const compact = !!n.parentElement.closest('h3, h4, td, th');  // beside the paper's own title: the id is enough
      if (!seen.has(block)) seen.set(block, new Set());
      const here = seen.get(block);
      const frag = document.createDocumentFragment();
      let last = 0;
      const s = n.data;
      const re = new RegExp(CITE.source, 'g');
      let m;
      while ((m = re.exec(s))) {
        if (m.index > last) frag.appendChild(document.createTextNode(s.slice(last, m.index)));
        if (m[1]) {
          const aid = m[1];
          const p = st.papers.get(aid);
          const tr = p && p.tracks && p.tracks[0] ? trackOf(p.tracks[0]) : null;
          const again = here.has(aid);
          here.add(aid);
          frag.appendChild(h('button.rp-cite' + (again ? '.again' : compact ? '.id' : ''), { type: 'button', 'data-hue': (p && p.hue) || (tr && tr.hue) || null,
            'data-aid': aid, title: p ? p.title : aid, 'aria-label': p ? p.title : aid, onclick: (e) => { e.stopPropagation(); peek(aid, e.currentTarget); } },
          again ? '' : compact || !p ? aid : shortName(p.title, aid)));
        } else frag.appendChild(h('span.rp-cite.bad', { title: 'The model cited a paper the team never read: the citation was removed' }, 'unverified'));
        last = re.lastIndex;
      }
      if (last < s.length) frag.appendChild(document.createTextNode(s.slice(last)));
      n.parentNode.replaceChild(frag, n);
    }
  }

  function enhance(body, kind) {
    for (const t of body.querySelectorAll('table')) { const w = h('div.rp-tablewrap'); t.replaceWith(w); w.appendChild(t); }
    const used = new Set();
    const secs = [];
    let sec = null;
    for (const k of Array.from(body.children)) {
      if (k.tagName === 'H2') {
        const title = k.textContent.trim();
        const kindCls = (SECTION_KIND.find(([re]) => re.test(title)) || [null, 'plain'])[1];
        sec = h('section.rp-sec', { id: 'rp-' + slug(title, used), 'data-kind': kind === 'notebook' ? 'nb-wave' : kindCls });
        body.insertBefore(sec, k);
        sec.appendChild(k);
        secs.push({ el: sec, title });
        continue;
      }
      if (sec) sec.appendChild(k);
    }
    for (const s of secs) {
      const k = s.el.dataset.kind;
      if (k === 'dossier') { group(s.el, 'H4', 'rp-paper', ['H3', 'H2']); }
      else if (k === 'exps') group(s.el, 'H3', 'rp-exp', ['H2']);
      else if (k === 'notes' || k === 'nb-wave') group(s.el, 'H3', 'rp-entry', ['H2']);
      else if (k === 'waves') {
        group(s.el, 'H3', 'rp-wave', ['H2']);
        for (const w of s.el.querySelectorAll('.rp-wave')) {
          const head = w.firstElementChild;
          const d = h('details.rp-wave-d', null, h('summary', null, head.textContent));
          while (w.children.length > 1) d.appendChild(w.children[1]);
          head.remove();
          w.appendChild(d);
        }
      }
      if (k === 'findings') findings(s.el);
      if (k === 'answer') {
        for (const p of s.el.querySelectorAll('p')) {
          const mm = p.textContent.match(/^\s*Confidence:\s*(high|medium|low)\b[,:\s]*(.*)$/i);
          if (mm) { p.className = 'rp-conf'; p.dataset.level = mm[1].toLowerCase(); append(clear(p), [h('b', null, mm[1] + ' confidence'), mm[2] ? h('span', null, mm[2].replace(/^because\s*/i, 'because ')) : null]); }
        }
      }
    }
    for (const e of body.querySelectorAll('.rp-entry')) {
      const t = (e.firstElementChild && e.firstElementChild.textContent) || '';
      e.dataset.kind = /· read /.test(t) ? 'paper' : /· note/.test(t) ? 'note' : /closed/.test(t) ? 'wave' : 'other';
      const mm = t.match(/^(\d\d:\d\d) · (.*)$/);
      if (mm) { clear(e.firstElementChild).append(h('span.rp-when', null, mm[1]), h('span', null, mm[2])); }
    }
    citeChips(body);
    return secs;
  }

  function toc(secs) {
    if (secs.length < 2) return null;
    const links = secs.map((s) => h('a.rp-toc-a', { href: '#' + s.el.id, onclick: (e) => { e.preventDefault(); s.el.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: 'start' }); } },
      s.title.replace(/\s*\(.*\)$/, '')));
    const nav = h('nav.rp-toc', { 'aria-label': 'Contents' }, h('div.micro.rp-toc-h', null, 'contents'), links);
    if (st.spy) st.spy.disconnect();
    st.spy = new IntersectionObserver((ents) => {
      for (const en of ents) {
        if (!en.isIntersecting) continue;
        const i = secs.findIndex((s) => s.el === en.target);
        links.forEach((a, j) => a.classList.toggle('on', j === i));
        if (narrow() && links[i]) links[i].scrollIntoView({ block: 'nearest', inline: 'center' });
      }
    }, { root: scroll, rootMargin: '-15% 0px -70% 0px' });
    secs.forEach((s) => st.spy.observe(s.el));
    return nav;
  }

  async function paintDoc(kind, keepScroll) {
    const top = keepScroll ? scroll.scrollTop : 0;
    let d = st.docs[kind];
    if (!d) {
      clear(scroll).appendChild(h('div.rp-wrap', null, h('div.rp-skel', null, h('i'), h('i'), h('i'), h('i'))));
      try { d = st.docs[kind] = await loadDoc(kind === 'report' ? 'living' : 'notebook'); }
      catch (e) {
        if (st.tab !== kind) return;
        clear(scroll).appendChild(h('div.rp-wrap', null, h('div.rp-empty', null, h('h2', null, kind === 'notebook' ? 'No notebook yet' : 'No report yet'),
          h('p.dim', null, kind === 'notebook' ? 'The notebook starts with the first paper the agents read.' : 'The report appears once the first papers are read.'), h('p.micro.dim', null, e.message))));
        return;
      }
    }
    if (st.tab !== kind) return;
    const head = splitHead(d.md);
    setText(barTitle, head.title || (kind === 'notebook' ? 'Lab notebook' : 'Report'));
    const body = h('div.md.rp-md' + (kind === 'notebook' ? '.nb' : ''));
    renderInto(body, head.body);
    const secs = enhance(body, kind);
    const article = h('article.rp-article', null, hero(head, kind), body,
      h('footer.rp-foot.micro.dim', null, kind === 'notebook' ? 'Written by the agents while they read. Numbers come from the paper cards.'
        : 'Every number comes from a quote in the paper (open a citation, then Read the card). Citations the team never read are marked unverified.'));
    clear(scroll).appendChild(h('div.rp-wrap', null, h('div.rp-layout', null, toc(secs), article)));
    scroll.scrollTop = top;
    if (kind === 'report') keep();
  }
  // A finished report goes into the library (and GitHub when connected) the moment it is shown: no save button.
  async function keep() {
    const o = ov();
    const m = o && o.mission;
    if (st.kept || !m || m.status !== 'done' || !m.has_final) return;
    st.kept = true;
    const d = standalone(true);
    if (!d) return;
    const r = await keepReport(m.id, d.html);
    if (!r) { st.kept = false; return; }
    keptEl.hidden = false;
    clear(keptEl).append(icon('check', 13), r.in_github ? 'In your library and GitHub' : r.pushing ? 'In your library · saving to GitHub' : 'In your library');
    keptEl.title = r.in_github || r.pushing ? 'Kept on this box and in GitHub: it opens from the Library on any box' : 'Kept on this box. Connect GitHub in the Library to keep it past this session.';
  }

  // ---------- papers ----------
  function paintPapers() {
    setText(barTitle, 'Papers');
    const all = Array.from(st.papers.values());
    const search = h('input.input.rp-search', { type: 'search', placeholder: 'Search titles, methods, numbers', value: st.filter.q, 'aria-label': 'Search the papers',
      oninput: (e) => { st.filter.q = e.target.value; paintGrid(); } });
    const chip = (tid, label, hue) => h('button.rp-fchip', { 'aria-pressed': String(st.filter.track === tid), 'data-hue': hue || null,
      onclick: () => { st.filter.track = tid; chips.querySelectorAll('.rp-fchip').forEach((b) => b.setAttribute('aria-pressed', String(b === chipEls[tid]))); paintGrid(); } },
    hue ? h('i') : null, label);
    const chipEls = {};
    const chips = h('div.rp-fchips', null, [['', 'All', null], ...st.tracks.map((t) => [t.id, t.name, t.hue])].map(([tid, label, hue]) => (chipEls[tid] = chip(tid, label, hue))));
    const grid = h('div.rp-grid');
    const count = h('div.micro.dim');
    function paintGrid() {
      const q = st.filter.q.trim().toLowerCase();
      const rows = all.filter((p) => (!st.filter.track || (p.tracks || []).includes(st.filter.track))
        && (!q || [p.title, p.one_line, p.method, p.best, p.id].join(' ').toLowerCase().includes(q)));
      setText(count, `${rows.length} of ${all.length} papers`);
      clear(grid).append(...rows.map((p) => tile(p)));
      if (!rows.length) grid.appendChild(h('div.rp-empty', null, h('p.dim', null, all.length ? 'No paper matches.' : 'No papers read yet.')));
    }
    function tile(p) {
      const tr = p.tracks && p.tracks[0] ? trackOf(p.tracks[0]) : null;
      return h('button.rp-tile', { 'data-hue': p.hue || null, onclick: () => openCard(p.id) },
        h('div.rp-tile-top', null, h('span.mono', null, p.id), p.published || p.submitted ? h('span.micro.dim', { title: 'Published' }, p.published || p.submitted.replace(/^\w{3}, /, '')) : null,
          h('span.spacer'), p.repo ? h('span.rp-badge', { title: 'Official code' }, 'code') : null, p.grade ? h('span.rp-badge.g', null, p.grade) : null),
        h('div.rp-tile-title', null, p.title || p.id),
        h('div.rp-tile-line', null, p.one_line),
        p.best ? h('div.rp-best', null, h('i'), p.best) : null,
        tr ? h('div.micro.rp-tile-tr', null, tr.name) : null);
    }
    clear(scroll).appendChild(h('div.rp-wrap', null, h('div.rp-papers', null,
      h('div.rp-papers-head', null, h('h1.rp-title.sm', null, 'Every paper the team read'), count),
      h('div.rp-ptools', null, search, chips), grid)));
    paintGrid();
  }

  // ---------- conversations: every exchange between the agents and the models, in full (web/js/exchanges.js) ----------
  function paintConv() {
    setText(barTitle, 'Conversations');
    const panel = exchangePanel({ scroll,
      listUrl: (p) => { if (wanted) p.set('mission', wanted); return '/api/research/calls?' + p.toString(); },
      fullUrl: (n) => `/api/research/calls/${n}${wanted ? '?mission=' + enc(wanted) : ''}`,
      who: (t) => { const tr = t ? trackOf(t) : null; return { name: tr ? tr.name : (t || 'team'), hue: tr && tr.hue }; } });
    clear(scroll).appendChild(h('div.rp-wrap', null, panel.el));
    st.convRefresh = panel.refresh;
    panel.reload().then(() => { scroll.scrollTop = scroll.scrollHeight; });
  }

  // ---------- peek ----------
  function hidePeek() { peekEl.hidden = true; peekEl.classList.remove('wide'); clear(peekEl); }
  function peek(aid, anchor) {
    const p = st.papers.get(aid);
    clear(peekEl);
    peekEl.classList.remove('wide');
    peekEl.dataset.hue = (p && p.hue) || '';
    const tr = p && p.tracks && p.tracks[0] ? trackOf(p.tracks[0]) : null;
    append(peekEl, [
      h('div.rp-peek-top', null, h('span.mono', null, aid), tr ? h('span.micro', null, tr.name) : null, h('span.spacer'),
        h('button.btn.ghost.sm.icon', { 'aria-label': 'Close', onclick: hidePeek }, icon('x', 14))),
      h('div.rp-peek-title', null, p ? p.title : 'A paper the team read'),
      p && p.published ? h('div.rp-pub', null, 'Published ' + p.published) : null,
      p && p.one_line ? h('p.rp-peek-line', null, p.one_line) : null,
      p && p.best ? h('div.rp-best', null, h('i'), p.best) : null,
      p && p.limits && p.limits[0] ? h('p.rp-peek-lim', null, h('b', null, 'Limitation. '), p.limits[0]) : null,
      h('div.rp-peek-act', null,
        h('button.btn.sm.brand', { onclick: () => openCard(aid) }, icon('file', 13), 'Read the card'),
        h('a.btn.sm', { href: `https://arxiv.org/abs/${aid}`, target: '_blank', rel: 'noopener noreferrer' }, 'arXiv'),
        p && p.repo ? h('a.btn.sm', { href: p.repo, target: '_blank', rel: 'noopener noreferrer' }, 'Code') : null)]);
    peekEl.hidden = false;
    if (narrow() || !anchor) { peekEl.style.left = peekEl.style.top = ''; peekEl.classList.add('sheet'); return; }
    peekEl.classList.remove('sheet');
    const r = anchor.getBoundingClientRect();
    const w = Math.min(380, innerWidth - 32);
    const left = Math.max(16, Math.min(r.left - 12, innerWidth - w - 16));
    peekEl.style.left = left + 'px';
    peekEl.style.top = '0px';
    const ph = peekEl.offsetHeight;
    const below = r.bottom + 10 + ph < innerHeight - 12;
    peekEl.style.top = (below ? r.bottom + 10 : Math.max(12, r.top - ph - 10)) + 'px';
  }
  async function openCard(aid) {
    const p = st.papers.get(aid);
    clear(peekEl);
    peekEl.classList.add('wide');
    peekEl.classList.remove('sheet');
    peekEl.style.left = peekEl.style.top = '';
    peekEl.dataset.hue = (p && p.hue) || '';
    const body = h('div.md.rp-card-md', null, h('div.rp-skel', null, h('i'), h('i'), h('i')));
    peekEl.append(h('div.rp-peek-top', null, h('span.mono', null, aid), h('span.spacer'),
      h('a.btn.sm', { href: `https://arxiv.org/abs/${aid}`, target: '_blank', rel: 'noopener noreferrer' }, 'arXiv'),
      h('button.btn.ghost.sm.icon', { 'aria-label': 'Close', onclick: hidePeek }, icon('x', 14))),
    h('div.rp-card-scroll', null, body));
    peekEl.hidden = false;
    try { const r = await get(`/api/research/card/${enc(aid)}${wanted ? '?mission=' + enc(wanted) : ''}`); renderInto(body, r.md || ''); citeChips(body); }
    catch (e) { clear(body).appendChild(h('p.dim', null, e.message)); }
  }

  // ---------- actions ----------
  function download() {
    const kind = st.tab === 'notebook' ? 'notebook' : 'report';
    let text = st.docs[kind] && st.docs[kind].md;
    if (st.tab === 'papers') {
      text = '# Papers\n\n' + Array.from(st.papers.values()).map((p) => `- [${p.id}] **${p.title}** (published ${p.published || 'date unknown'}): ${p.one_line}${p.best ? ' (' + p.best + ')' : ''} https://arxiv.org/abs/${p.id}`).join('\n') + '\n';
    }
    if (!text) { toast('Nothing to download yet', { tone: 'sun' }); return; }
    const o = ov();
    const name = `sabha-${st.tab}-${(o && o.mission && o.mission.id) || 'research'}.md`;
    const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown' }));
    const a = h('a', { href: url, download: name });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }
  // The page as one self-contained document: the reader's DOM as it is now, every stylesheet of the app inlined,
  // the current theme. Citation chips become arXiv links, the question and the wave chapters are open. Used for the
  // .html download and for the PDF (the app itself is a fixed-height screen, so printing it gave one page).
  function standalone(adaptive) {
    const wrap = scroll.querySelector('.rp-wrap');
    if (!wrap) return null;
    const clone = wrap.cloneNode(true);
    for (const d of clone.querySelectorAll('details')) d.setAttribute('open', '');
    for (const q of clone.querySelectorAll('.rp-q')) q.classList.add('open');
    for (const b of clone.querySelectorAll('.rp-q-more, .rp-skel')) b.remove();
    for (const a of clone.querySelectorAll('.rp-toc-a.on')) a.classList.remove('on');
    for (const b of clone.querySelectorAll('button.rp-cite[data-aid]')) {
      const a = document.createElement('a');
      a.className = b.className; a.href = 'https://arxiv.org/abs/' + b.dataset.aid; a.target = '_blank'; a.rel = 'noopener noreferrer';
      a.title = b.title; if (b.dataset.hue) a.dataset.hue = b.dataset.hue;
      a.textContent = b.textContent; b.replaceWith(a);
    }
    for (const b of clone.querySelectorAll('button.rp-tile')) {
      const d = document.createElement('div');
      d.className = b.className; if (b.dataset.hue) d.dataset.hue = b.dataset.hue;
      while (b.firstChild) d.appendChild(b.firstChild);
      b.replaceWith(d);
    }
    let css = '';
    for (const sh of Array.from(document.styleSheets)) {
      try { css += Array.from(sh.cssRules).map((r) => r.cssText).join('\n') + '\n'; } catch { /* a cross-origin sheet (fonts): linked below */ }
    }
    const title = (barTitle.textContent || 'Sabha report').trim();
    const esc = (s) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    const theme = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
    const saved = `Saved from Sabha on ${new Date().toLocaleString()}. Citations link to arXiv.`;
    const html = '<!doctype html><html lang="en" data-theme="' + theme + '"><head><meta charset="utf-8">'
      + '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="' + theme + '">'
      + '<title>' + esc(title) + '</title>'
      + (adaptive ? '<script>try{document.documentElement.dataset.theme=matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"}catch(e){}</script>' : '')
      + '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:opsz,wght@14..32,300..700&family=Geist+Mono:wght@400;500&display=swap">'
      + '<style>' + css + '\n' + STANDALONE_CSS + '</style></head><body class="rp-standalone"><div class="rp open"><div class="rp-scroll">'
      + clone.outerHTML.replace('</article>', '<p class="rp-saved">' + esc(saved) + '</p></article>')
      + '</div></div></body></html>';
    return { html, title };
  }
  const fileName = (title, ext) => (title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'sabha-report') + ext;
  function savePage() {
    const d = standalone(true);
    if (!d) { toast('Nothing to save yet', { tone: 'sun' }); return; }
    const url = URL.createObjectURL(new Blob([d.html], { type: 'text/html' }));
    const a = h('a', { href: url, download: fileName(d.title, '.html') });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    toast('Page saved', { sub: 'One .html file: open it in any browser, it looks like this and works offline (fonts need the web).', tone: 'mint', timeout: 5000 });
  }
  function print() {
    const d = standalone();
    if (!d) { toast('Nothing to print yet', { tone: 'sun' }); return; }
    const f = h('iframe', { 'aria-hidden': 'true', tabindex: '-1', style: 'position:fixed;left:-12000px;top:0;width:1000px;height:800px;border:0;' });
    document.body.appendChild(f);
    f.onload = async () => {
      const w = f.contentWindow;
      try { await Promise.race([w.document.fonts.ready, new Promise((r) => setTimeout(r, 2500))]); } catch { /* print anyway */ }
      setTimeout(() => {
        const t = document.title;
        document.title = d.title;  // the PDF's suggested file name
        try { w.focus(); w.print(); } finally { document.title = t; setTimeout(() => f.remove(), 60000); }
      }, 250);
    };
    f.srcdoc = d.html;
  }
  function paintRefine() {
    const o = ov();
    const m = o && o.mission;
    const r = m && m.refining;
    const ended = m && m.status === 'done';
    refineBtn.hidden = !ended || st.tab === 'papers' || st.tab === 'talk';
    refineBtn.disabled = !!(r && r.running);
    refineBtn.classList.toggle('brand', !!(ended && !m.has_final));
    setText(refineBtn.lastChild, r && r.running ? 'Refining…' : m && m.has_final ? 'Refine again' : 'Write the finished report');
    refineBtn.title = r && r.running ? 'The model is rewriting the report from the notebook and the cards (a few minutes)'
      : 'Rewrite the finished report from the notebook, the cards and the state of knowledge (uses the box\'s models, a few minutes)';
  }
  async function refine() {
    const o = ov();
    const m = o && o.mission;
    try {
      await post('/api/research/refine', { mission: (m && m.id) || wanted || '' });
      toast('Refining the report', { sub: 'The model writes the answer, the key findings and the experiments; the tables and the paper dossier come from the cards. A few minutes.', tone: 'mint', timeout: 7000 });
      if (m) m.refining = { running: true };
      paintRefine();
      clearInterval(st.refineTimer);
      st.refineTimer = setInterval(async () => {
        try {
          const d = await get(`/api/research${wanted ? '?mission=' + enc(wanted) : ''}`);
          const rf = d.mission && d.mission.refining;
          if (m) { m.refining = rf; m.has_final = d.mission.has_final; }
          paintRefine();
          if (!rf || !rf.running) {
            clearInterval(st.refineTimer);
            if (rf && rf.error) toast('The report was not refined', { sub: rf.error, tone: 'coral', timeout: 9000 });
            else { toast('The finished report is ready', { tone: 'mint' }); st.docs = {}; await loadPapers(); show(st.tab === 'papers' ? 'report' : st.tab); }
          }
        } catch { /* try again next tick */ }
      }, 10000);
    } catch (e) { toast('Could not refine', { sub: e.message, tone: 'coral', timeout: 8000 }); }
  }

  // ---------- Agent Report Guide: automatically navigates & spotlights the most important aspects ----------
  const guide = { open: false, busy: false, playing: true, voice: false, idx: 0, stops: [], nodes: [], timer: 0, spotEl: null, elapsed: 0, raf: 0, startedAt: 0 };

  function collectLandmarks() {
    const art = scroll.querySelector('.rp-article');
    if (!art) return [];
    const picks = [];
    const seen = new Set();
    const add = (el, kind, label) => {
      if (!el || seen.has(el)) return;
      const txt = (el.textContent || '').replace(/\s+/g, ' ').trim();
      if (txt.length < 24) return;
      seen.add(el);
      picks.push({ el, kind, label: label || kind, snippet: txt.slice(0, 420) });
    };
    const ans = art.querySelector('.rp-sec[data-kind="answer"]');
    if (ans) add(ans, 'answer', 'The answer');
    art.querySelectorAll('.rp-finding').forEach((f, i) => {
      const hEl = f.querySelector('.rp-fhead strong');
      add(f, 'finding', `Finding ${i + 1}: ${(hEl && hEl.textContent.trim()) || f.textContent.trim().slice(0, 60)}`);
    });
    const cmp = art.querySelector('.rp-sec[data-kind="compare"] .rp-tablewrap') || art.querySelector('.rp-sec[data-kind="compare"]');
    if (cmp) add(cmp, 'compare', 'How the papers compare');
    art.querySelectorAll('.rp-exp').forEach((ex, i) => {
      const hEl = ex.querySelector('h3');
      add(ex, 'experiment', (hEl && hEl.textContent.trim()) || `Experiment ${i + 1}`);
    });
    const openSec = art.querySelector('.rp-sec[data-kind="open"]');
    if (openSec) add(openSec, 'open', 'What is still open & dead ends');
    if (picks.length < 3) {
      art.querySelectorAll('.rp-sec').forEach((s) => {
        const h2 = s.querySelector('h2');
        add(s, s.dataset.kind || 'section', (h2 && h2.textContent.trim()) || 'Section');
      });
    }
    return picks.slice(0, 18);
  }

  function fallbackStops(nodes) {
    const out = [];
    const take = (kind, tag, max = 1) => {
      let c = 0;
      for (let i = 0; i < nodes.length && c < max; i++) {
        if (nodes[i].kind !== kind) continue;
        const first = nodes[i].snippet.replace(/^0?\d\s*/, '').split(/(?<=[.!?])\s+/).slice(0, 2).join(' ').slice(0, 220);
        out.push({ target: i, tag, title: nodes[i].label.slice(0, 72), note: first || nodes[i].snippet.slice(0, 180), seconds: 10 });
        c++;
      }
    };
    take('answer', 'Bottom Line', 1);
    take('finding', 'Key Finding', 2);
    take('compare', 'Comparison', 1);
    take('experiment', 'Next Experiment', 1);
    take('open', 'Open Frontier', 1);
    if (!out.length) {
      nodes.slice(0, 5).forEach((n, i) => out.push({ target: i, tag: `Highlight ${i + 1}`, title: n.label.slice(0, 72), note: n.snippet.slice(0, 200), seconds: 9 }));
    }
    return out;
  }

  function clearGuideTimers() {
    clearTimeout(guide.timer); guide.timer = 0;
    cancelAnimationFrame(guide.raf); guide.raf = 0;
    try { if ('speechSynthesis' in window) window.speechSynthesis.cancel(); } catch { /* ignore */ }
  }

  function stopGuide() {
    clearGuideTimers();
    if (guide.spotEl) { guide.spotEl.classList.remove('rp-guide-spot'); guide.spotEl = null; }
    guide.open = false; guide.busy = false;
    guideEl.hidden = true;
    root.classList.remove('rp-guiding');
    guideBtn.classList.remove('active');
    setText(guideBtn.lastChild, 'Guide me');
  }

  function toggleGuidePlay() {
    guide.playing = !guide.playing;
    if (guide.playing) scheduleNextStop(); else clearGuideTimers();
    paintGuide();
  }

  function stepGuide(delta) {
    if (!guide.stops.length) return;
    const next = (guide.idx + delta + guide.stops.length) % guide.stops.length;
    goGuide(next);
  }

  function speakStop(s) {
    try {
      if (!guide.voice || !('speechSynthesis' in window)) return false;
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(`${s.title}. ${s.note}`);
      u.rate = 1.04;
      u.onend = () => { if (guide.open && guide.playing && guide.idx < guide.stops.length - 1) goGuide(guide.idx + 1); };
      window.speechSynthesis.speak(u);
      return true;
    } catch { return false; }
  }

  function scheduleNextStop() {
    clearGuideTimers();
    if (!guide.open || !guide.playing || !guide.stops.length) return;
    const s = guide.stops[guide.idx];
    if (guide.voice && speakStop(s)) return;
    const dur = Math.max(6, Math.min(18, Number(s.seconds) || 10)) * 1000;
    guide.startedAt = performance.now();
    const fill = guideEl.querySelector('.rp-g-prog i');
    const tick = (nowTs) => {
      if (!guide.open || !guide.playing) return;
      const pct = Math.min(100, ((nowTs - guide.startedAt) / dur) * 100);
      if (fill) fill.style.width = pct.toFixed(1) + '%';
      if (pct < 100) guide.raf = requestAnimationFrame(tick);
    };
    guide.raf = requestAnimationFrame(tick);
    guide.timer = setTimeout(() => {
      if (!guide.open || !guide.playing) return;
      if (guide.idx < guide.stops.length - 1) goGuide(guide.idx + 1);
      else { guide.playing = false; paintGuide(); }
    }, dur);
  }

  function goGuide(i) {
    if (!guide.stops.length) return;
    guide.idx = Math.max(0, Math.min(i, guide.stops.length - 1));
    const s = guide.stops[guide.idx];
    if (guide.spotEl) guide.spotEl.classList.remove('rp-guide-spot');
    const node = guide.nodes[s.target];
    if (node && node.el && document.contains(node.el)) {
      guide.spotEl = node.el;
      node.el.classList.add('rp-guide-spot');
      node.el.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', block: 'center' });
    }
    paintGuide();
    if (guide.playing) scheduleNextStop();
    else { clearGuideTimers(); if (guide.voice) speakStop(s); }
  }

  function paintGuide() {
    if (!guide.open) { guideEl.hidden = true; return; }
    guideEl.hidden = false;
    if (guide.busy) {
      clear(guideEl).append(
        h('div.rp-g-top', null,
          h('span.rp-g-badge', null, h('i'), 'Agent Guide'),
          h('span.rp-g-meta', null, 'Reading the report to pick the key highlights…'),
          h('button.btn.ghost.icon.sm', { title: 'Cancel', onclick: stopGuide }, icon('x', 15))));
      return;
    }
    const s = guide.stops[guide.idx] || {};
    const dots = guide.stops.map((stItem, idx) => h('button.rp-g-dot' + (idx === guide.idx ? '.on' : ''), {
      type: 'button', title: `${idx + 1}. ${stItem.title}`, 'aria-label': `Go to stop ${idx + 1}: ${stItem.title}`,
      onclick: () => goGuide(idx),
    }));
    clear(guideEl).append(
      h('div.rp-g-prog', null, h('i', { style: { width: guide.playing ? '0%' : '100%' } })),
      h('div.rp-g-top', null,
        h('span.rp-g-badge', null, h('i'), s.tag || 'Highlight'),
        h('span.rp-g-step.mono', null, `${guide.idx + 1} / ${guide.stops.length}`),
        h('div.rp-g-dots', null, dots),
        h('div.rp-g-ctrl', null,
          h('button.btn.ghost.sm', { title: 'Previous stop (←)', onclick: () => stepGuide(-1) }, '←'),
          h('button.btn.sm' + (guide.playing ? '.brand' : ''), { title: guide.playing ? 'Pause auto-tour (Space)' : 'Resume auto-tour (Space)', onclick: toggleGuidePlay },
            icon(guide.playing ? 'stop' : 'play', 12), guide.playing ? 'Auto' : 'Play'),
          h('button.btn.ghost.sm', { title: 'Next stop (→)', onclick: () => stepGuide(1) }, '→'),
          h('button.btn.ghost.icon.sm' + (guide.voice ? '.on' : ''), {
            title: guide.voice ? 'Mute guide voice' : 'Read guide stops aloud',
            onclick: () => { guide.voice = !guide.voice; if (guide.voice) speakStop(s); else clearGuideTimers(); paintGuide(); if (guide.playing && !guide.voice) scheduleNextStop(); },
          }, icon('speaker', 14)),
          h('button.btn.ghost.icon.sm', { title: 'Close guide (Esc)', onclick: stopGuide }, icon('x', 15)))),
      h('div.rp-g-title', null, s.title || ''),
      h('p.rp-g-note', null, s.note || ''));
  }

  async function startGuide() {
    if (guide.open) { stopGuide(); return; }
    if (st.tab !== 'report' && st.tab !== 'notebook') { show('report'); await new Promise((r) => setTimeout(r, 120)); }
    const nodes = collectLandmarks();
    if (!nodes.length) { toast('Open a report first', { sub: 'Wait until the first sections appear, then tap Guide me.', tone: 'sun' }); return; }
    guide.nodes = nodes;
    guide.open = true;
    guide.busy = true;
    guide.playing = true;
    root.classList.add('rp-guiding');
    guideBtn.classList.add('active');
    setText(guideBtn.lastChild, 'Stop guide');
    paintGuide();

    let stops = null;
    try {
      const outline = nodes.map((n, i) => `[${i}] (${n.kind}) ${n.label}: ${n.snippet}`).join('\n');
      const r = await post('/api/fleet/v1/chat/completions', {
        model: 'deep',
        temperature: 0.2,
        max_tokens: 750,
        chat_template_kwargs: { enable_thinking: false },
        messages: [
          { role: 'system', content: 'You are Sabha Lead, an incisive research guide walking the owner through a finished report. Pick the 5 or 6 MOST important landmarks in reading order (bottom line, strongest findings with numbers, comparison takeaway, best experiment, biggest open question). Reply with ONLY a valid JSON array of objects: [{"target": <int index>, "tag": "<2-3 word label>", "title": "<crisp headline <= 65 chars>", "note": "<2 concise sentences highlighting the concrete takeaway and why it matters>", "seconds": 10}]. No markdown fences, no commentary.' },
          { role: 'user', content: `Report title: ${barTitle.textContent || 'Research report'}\n\nLandmarks:\n${outline}` },
        ],
      });
      const raw = (((r && r.choices && r.choices[0] && r.choices[0].message && r.choices[0].message.content) || '').replace(/<think>[\s\S]*?<\/think>/gi, '').trim());
      const m = raw.match(/\[[\s\S]*\]/);
      if (m) {
        const parsed = JSON.parse(m[0]);
        if (Array.isArray(parsed)) {
          stops = parsed
            .filter((x) => x && Number.isInteger(x.target) && x.target >= 0 && x.target < nodes.length && x.note)
            .slice(0, 7);
        }
      }
    } catch { /* fall back gracefully if model is restarting or busy */ }

    if (!guide.open) return; // user closed while loading
    guide.busy = false;
    guide.stops = (stops && stops.length >= 2) ? stops : fallbackStops(nodes);
    goGuide(0);
  }

  // ---------- tabs & polling ----------
  function show(k) {
    st.tab = k;
    tabBtns.forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === k)));
    hidePeek();
    if (guide.open && k !== 'report' && k !== 'notebook') stopGuide();
    guideBtn.hidden = k === 'papers' || k === 'talk';
    paintRefine();
    if (k === 'papers') paintPapers(); else if (k === 'talk') paintConv(); else paintDoc(k, false);
  }
  async function poll() {
    if (document.hidden) return;
    if (st.tab === 'talk') { if (st.convRefresh) st.convRefresh(); return; }
    const o = ov();
    if (!o || !o.mission || o.mission.status === 'done') return;
    try {
      const kind = st.tab === 'notebook' ? 'notebook' : 'report';
      const d = await loadDoc(kind === 'report' ? 'living' : 'notebook');
      const old = st.docs[kind];
      if (!old || old.md !== d.md) {
        st.docs[kind] = d;
        await loadPapers();
        if (st.tab === kind && peekEl.hidden) paintDoc(kind, true);
      }
    } catch { /* keep what is shown */ }
  }

  const api = {
    close() {
      if (current !== api) return;
      current = null;
      stopGuide();
      clearInterval(st.timer); clearInterval(st.refineTimer);
      if (st.spy) st.spy.disconnect();
      removeEventListener('keydown', onKey);
      document.removeEventListener('pointerdown', onDocClick, true);
      root.classList.remove('open');
      document.documentElement.classList.remove('rp-open');
      setTimeout(() => root.remove(), reduced() ? 0 : 380);
    },
  };
  current = api;
  loadPapers().then(() => show(opts.tab || 'report'));
  st.timer = setInterval(poll, POLL_MS);
  return api;
}
