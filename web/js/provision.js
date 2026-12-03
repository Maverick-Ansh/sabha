// Models agents added for their work (PROTOCOL.md section 26), on the Nirmana page: each one's state, the hub's
// test of it, its steps, and Test again / Remove. The owner can add one here too (the hub tests it the same way).
import { h, icon, replace } from './dom.js';
import { get, post, del, enc } from './api.js';
import { fmtAgo } from './format.js';
import { toast } from './notify.js';

const PILL = { ready: ['done', 'ready'], failed: ['failed', 'failed'], no_room: ['needs', 'no room'], removed: ['queued', 'removed'],
  queued: ['running', 'queued'], sizing: ['running', 'sizing'], loading: ['running', 'loading'], testing: ['running', 'testing'] };

export function createAgentModels() {
  const list = h('div.pv-list');
  const input = h('input.input.pv-in', { placeholder: 'owner/name of a Hugging Face model, e.g. ProsusAI/finbert', spellcheck: 'false',
    onkeydown: (e) => { if (e.key === 'Enter') add(); } });
  const addBtn = h('button.btn.sm', { onclick: () => add() }, icon('plus', 13), 'Add and test');
  const el = h('section.nm-sec.pv', null,
    h('div.nm-sec-h', null, h('h2', null, 'Added by agents'), h('span.nm-by', null, 'Each one is tested before anyone can use it')),
    h('div.pv-add', null, input, addBtn), list);
  let last = '';

  async function add() {
    const hf = input.value.trim();
    if (!hf) return;
    addBtn.disabled = true;
    try { await post('/api/provision', { hf, by: 'owner' }); input.value = ''; toast('Testing it', { tone: 'mint', sub: hf }); refresh(); }
    catch (e) { toast('Not added', { tone: 'coral', sub: e.message }); }
    addBtn.disabled = false;
  }

  async function refresh() {
    let d;
    try { d = await get('/api/provision'); } catch { return; }
    const recs = d.models || [];
    const key = JSON.stringify(recs.map((r) => [r.id, r.status, (r.steps || []).length, r.updated]));
    if (key === last) return;
    last = key;
    if (!recs.length) {
      replace(list, h('div.empty-note', null, 'No model added yet. An agent adds one with the models command when its work needs it (sentiment of a text column, embeddings, OCR, another language model).'));
      return;
    }
    replace(list, recs.map(card));
  }

  function card(r) {
    const [cls, label] = PILL[r.status] || ['queued', r.status];
    const t = r.test || {};
    const probes = (t.probes || []).map((p) => h('div.pv-probe', { class: p.ok ? 'ok' : 'bad' },
      h('b', null, p.ok ? 'passed ' : 'failed '), h('span', null, `“${p.prompt.slice(0, 70)}”`), ' → ', h('code', null, (p.answer || p.error || '').slice(0, 120)),
      p.tok_s ? h('span.pv-dim', null, ` · ${p.tok_s} tok/s`) : null));
    const sample = t.output != null ? h('div.pv-probe.ok', null, h('b', null, 'sample '), h('code', null, JSON.stringify(t.output).slice(0, 200)),
      h('span.pv-dim', null, ` · ${t.device || ''}, loads in ${t.load_s ?? '?'} s`)) : null;
    const steps = h('details.pv-steps', null, h('summary', null, `Steps (${(r.steps || []).length})`),
      (r.steps || []).map((s) => h('div', null, h('span.pv-dim', null, fmtAgo(s.t) + ' '), s.text)));
    const live = !['failed', 'no_room', 'removed'].includes(r.status);
    return h('div.card.pv-card', null,
      h('div.pv-head', null, h('span', { class: 'status ' + cls }, label),
        h('b.pv-hf', null, r.hf),
        h('span.pv-tag', null, r.kind === 'llm' ? `language model${r.role ? ' · ' + r.role : ''}` : (r.task || 'tool')),
        h('span.spacer'),
        h('span.pv-dim', null, `${r.by || ''} · ${fmtAgo(r.created)}`),
        r.status === 'ready' ? h('button.btn.ghost.sm', { title: 'Run the test again', onclick: async () => {
          try { await post(`/api/provision/${enc(r.id)}/test`); refresh(); } catch (e) { toast('Test failed to run', { tone: 'coral', sub: e.message }); }
        } }, icon('refresh', 13)) : null,
        live ? h('button.btn.ghost.sm', { title: r.kind === 'llm' ? 'Remove it from the box (its GPU memory comes back)' : 'Remove it and its download', onclick: async () => {
          try { await del(`/api/provision/${enc(r.id)}`); refresh(); } catch (e) { toast('Could not remove', { tone: 'coral', sub: e.message }); }
        } }, icon('trash', 13)) : null),
      r.why ? h('div.pv-why', null, r.why) : null,
      probes, sample,
      r.error ? h('div.pv-err', null, r.error) : null,
      steps);
  }

  return { el, refresh };
}
