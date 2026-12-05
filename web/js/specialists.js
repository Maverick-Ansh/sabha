// Specialists (PROTOCOL.md section 27), on the Nirmana page: give Sabha a task, the deep model searches Hugging Face,
// hires the best specialist for it, writes its brief, tries it, runs the whole task and comes back with a review.
// Each job shows its live steps, the brief it wrote for the specialist, the report and every answer.
import { h, icon, replace } from './dom.js';
import { get, post, enc } from './api.js';
import { fmtAgo } from './format.js';
import { renderInto } from './md.js';
import { toast } from './notify.js';

const PILL = { queued: ['queued', 'queued'], starting: ['running', 'starting'], searching: ['running', 'searching'],
  reading: ['running', 'reading cards'], choosing: ['running', 'choosing'], briefing: ['running', 'briefing'],
  trial: ['running', 'trying it'], reviewing: ['running', 'reviewing'], done: ['done', 'done'], failed: ['failed', 'failed'] };
const KINDS = [['', 'Let Sabha decide'], ['label', 'One label each'], ['entities', 'Names and things in text'], ['number', 'A number each'],
  ['code', 'Code'], ['text', 'Text (translation, summary, transcript...)']];

export function createSpecialists() {
  const brief = h('textarea.input.sp-brief', { rows: 2, placeholder: 'What should be done? e.g. "Transcribe these voice notes", "Tag each review as positive, negative or mixed", "Translate these lines into Hindi"' });
  const texts = h('textarea.input.sp-texts', { rows: 4, placeholder: 'Inputs, one per line (or give drive files below)' });
  const examples = h('textarea.input.sp-texts', { rows: 2, placeholder: 'Examples with the right answer (optional, they make the choice much better), one per line:  input => answer' });
  const files = h('input.input', { placeholder: 'Drive files or a folder (optional), e.g. calls/ or reviews.csv', spellcheck: 'false' });
  const column = h('input.input.sp-col', { placeholder: 'column', spellcheck: 'false', title: 'For a csv or xlsx file: the column to work on' });
  const kind = h('select.input.sp-kind', null, KINDS.map(([v, l]) => h('option', { value: v }, l)));
  const labels = h('input.input', { placeholder: 'the labels, comma separated', hidden: true });
  kind.onchange = () => { labels.hidden = !['label', 'entities'].includes(kind.value); labels.placeholder = kind.value === 'entities' ? 'the types, comma separated (e.g. PER, ORG, LOC)' : 'the labels, comma separated'; };
  const hireBtn = h('button.btn.brand.sm', { onclick: () => hire() }, icon('spark', 13), 'Hire a specialist');
  const list = h('div.sp-list');
  const el = h('section.nm-sec.sp', null,
    h('div.nm-sec-h', null, h('h2', null, 'Specialists'), h('span.nm-by', null, 'Sabha finds the best model for a task on Hugging Face, checks it, runs it, and comes back')),
    h('div.card.sp-form', null, brief, texts, examples, h('div.sp-row', null, files, column, kind, labels, h('span.spacer'), hireBtn)),
    list);
  const open = new Set();
  const details = new Map(); // id -> last detail payload
  let last = '';

  async function hire() {
    const b = brief.value.trim();
    if (!b) { brief.focus(); return; }
    const body = { brief: b, texts: texts.value };
    if (examples.value.trim()) body.examples = examples.value;
    const fs = files.value.split(',').map((s) => s.trim()).filter(Boolean);
    if (fs.length) body.files = fs;
    if (column.value.trim()) body.column = column.value.trim();
    if (kind.value) {
      body.output = { kind: kind.value };
      const ls = labels.value.split(',').map((s) => s.trim()).filter(Boolean);
      if (kind.value === 'label') body.output.labels = ls;
      if (kind.value === 'entities') body.output.types = ls;
    }
    hireBtn.disabled = true;
    try {
      const r = await post('/api/specialists', body);
      toast('Looking for a specialist', { tone: 'mint', sub: `${r.n} inputs${r.position ? ` · ${r.position} job(s) ahead` : ''}` });
      brief.value = ''; texts.value = ''; files.value = ''; examples.value = ''; open.add(r.id); last = ''; refresh();
    } catch (e) { toast('Not started', { tone: 'coral', sub: e.message }); }
    hireBtn.disabled = false;
  }

  async function refresh() {
    let d;
    try { d = await get('/api/specialists'); } catch { return; }
    const jobs = d.jobs || [];
    for (const id of open) {
      const j = jobs.find((x) => x.id === id);
      if (j && (!details.has(id) || details.get(id).job.updated !== j.updated || details.get(id).job.status !== j.status)) {
        try { details.set(id, await get(`/api/specialists/${enc(id)}`)); } catch { /* next tick */ }
      }
    }
    const key = JSON.stringify([jobs.map((j) => [j.id, j.status, j.last, j.updated]), [...open], [...details.values()].map((x) => x.job.updated)]);
    if (key === last) return;
    last = key;
    if (!jobs.length) {
      replace(list, h('div.empty-note', null, 'No job yet. Say what should be done, paste the inputs, and Sabha hires a model for it: a small model trained for exactly that task is often better and much faster than a big general one.'));
      return;
    }
    replace(list, jobs.map(card));
  }

  function card(j) {
    const [cls, label] = PILL[j.status] || ['queued', j.status];
    const isOpen = open.has(j.id);
    const d = details.get(j.id);
    return h('div.card.sp-card', null,
      h('div.pv-head', null, h('span', { class: 'status ' + cls }, label),
        h('b.sp-title', null, j.title),
        j.hired ? h('a.pv-tag', { href: `https://huggingface.co/${j.hired}`, target: '_blank', rel: 'noopener' }, j.hired) : null,
        h('span.spacer'),
        h('span.pv-dim', null, `${j.n || '?'} inputs · ${fmtAgo(j.created)}`),
        h('button.btn.ghost.sm', { onclick: () => { if (isOpen) open.delete(j.id); else open.add(j.id); last = ''; refresh(); } }, isOpen ? 'Close' : 'Open')),
      j.summary ? h('div.pv-why', null, j.summary) : (j.last ? h('div.pv-dim', null, j.last.slice(0, 260)) : null),
      isOpen && d ? body(d) : null);
  }

  function md(text) { const box = h('div.md.sp-md'); renderInto(box, text || ''); return box; }

  function body(d) {
    const st = d.job || {};
    const steps = h('div.sp-steps', null, (st.steps || []).map((s) => h('div', null, h('span.pv-dim', null, fmtAgo(s.t) + ' '), s.text)));
    const rows = (d.answers || []).slice(0, 60);
    const table = rows.length ? h('table.sp-table', null, h('tr', null, h('th', null, 'input'), h('th', null, 'answer')),
      rows.map((a) => h('tr', null, h('td', null, String(a.input || a.id).slice(0, 220)),
        h('td', null, typeof a.answer === 'string' ? a.answer.slice(0, 400) : JSON.stringify(a.answer))))) : null;
    return h('div.sp-body', null,
      d.report_md ? h('details.sp-sec', { open: true }, h('summary', null, 'Report'), md(d.report_md)) : null,
      table ? h('details.sp-sec', { open: true }, h('summary', null, `Answers (${(d.answers || []).length}${(d.answers || []).length >= 200 ? '+' : ''})`), table) : null,
      d.brief_md ? h('details.sp-sec', null, h('summary', null, 'The brief it wrote for the specialist'), md(d.brief_md)) : null,
      h('details.sp-sec', { open: !d.report_md }, h('summary', null, `Steps (${(st.steps || []).length})`), steps));
  }

  return { el, refresh };
}
