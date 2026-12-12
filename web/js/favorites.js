// Fan Favourites tab in Nirmana: curated & user-saved Multi-Agent Plays and Royal Agent Configs.
// 1-click "Open & Play" onto MakeYourWorkFlow stage, 1-click "Recruit to Talk" for agents,
// and "+ New Agent Config" to publish your own configs into Fan Favourites.

import { h, icon, clear, append } from './dom.js';
import { get, post, del } from './api.js';
import { agents, upsert } from './store.js';
import { kingBadge, ROYAL_AVATARS } from './avatars.js';
import { toast } from './notify.js';

const fill = (el, ...kids) => append(clear(el), kids);
const HUES = ['lilac', 'sky', 'mint', 'sun', 'rose', 'coral'];

export function createFanFavourites(hostEl, { onOpenPlay }) {
  let data = { plays: [], agents: [], categories: ['All'] };
  let cat = 'All';
  let loaded = false;

  const filterBar = h('div.ff-filters');
  const playsGrid = h('div.ff-grid');
  const agentsGrid = h('div.ff-agents-grid');

  const wrap = h('div.ff-wrap', null,
    h('div.ff-top', null,
      filterBar,
      h('button.btn.brand.sm', { onclick: () => openNewAgentConfig() }, icon('plus', 14), 'Save new agent config')),
    h('section.nm-sec', null,
      h('div.nm-sec-h', null,
        h('div.nm-sec-hl', null,
          h('h2', null, '★ Fan Favourite Plays'),
          h('p.nm-by', null, 'Battle-tested multi-agent workflows for Dual 9B — open on stage, remix wires, or run straight from Talk.'))),
      playsGrid),
    h('section.nm-sec', null,
      h('div.nm-sec-h', null,
        h('div.nm-sec-hl', null,
          h('h2', null, '👑 Royal Agent Configs'),
          h('p.nm-by', null, 'One-click recruit specialist agents with tuned personas & cute royal crests straight into Talk and Watch.'))),
      agentsGrid));

  hostEl.append(wrap);

  function paintFilters() {
    clear(filterBar);
    for (const c of data.categories || ['All']) {
      filterBar.append(h('button.btn.sm' + (cat === c ? '.brand' : '.ghost'), {
        onclick: () => { cat = c; paint(); },
      }, c));
    }
  }

  function crewNames() {
    return new Set(agents().map((a) => String(a.name || '').trim().toLowerCase()));
  }

  function paint() {
    paintFilters();
    clear(playsGrid);
    clear(agentsGrid);

    const plays = (data.plays || []).filter((p) => cat === 'All' || (p.category || 'Custom') === cat);
    if (!plays.length) playsGrid.append(h('div.empty-note', null, 'No plays in this category yet — star any workflow in MakeYourWorkFlow to add it here!'));
    for (const p of plays) {
      const cast = (p.nodes || []).map((n, idx) => {
        const hasLoop = (p.edges || []).some((e) => e.comm === 'feedback' && e.from === n.id);
        return h('span.ff-cast-item', { 'data-hue': n.hue || 'lilac' },
          idx > 0 ? h('span.ff-arr', null, '→') : null,
          kingBadge(n.kind === 'search' ? 'compass' : (n.kind === 'judge' ? 'owl' : 'crown'), 13),
          h('span', null, n.name),
          hasLoop ? h('span.ff-loop-tag', null, '🔁') : null);
      });

      const delBtn = !p.curated ? h('button.btn.ghost.icon.sm', {
        title: 'Remove from Fan Favourites',
        onclick: async () => {
          if (!confirm(`Remove "${p.name}" from Fan Favourites?`)) return;
          try { await del('/api/nirmana/favorites/' + p.id); toast('Removed', { body: p.name }); await refresh(); }
          catch (e) { toast('Failed', { body: e.message, tone: 'bad' }); }
        },
      }, icon('trash', 13)) : null;

      playsGrid.append(h('article.ff-card.card', null,
        h('div.ff-card-h', null,
          h('div.ff-card-t', null,
            h('b', null, p.name),
            h('span.nm-combo-tag' + (p.curated ? '' : '.mine'), null, p.badge || p.category || 'Play')),
          delBtn),
        h('p.ff-blurb', null, p.blurb || ''),
        h('div.ff-cast', null, cast),
        p.sample_prompt ? h('div.ff-sample', null, h('span.micro', null, 'Try prompt: '), `"${p.sample_prompt}"`) : null,
        h('div.ff-card-foot', null,
          h('span.micro', null, p.category || 'Custom'),
          h('button.btn.brand.sm', {
            onclick: () => onOpenPlay && onOpenPlay(p, false),
          }, icon('play', 12), 'Open on Stage'),
          p.sample_prompt ? h('button.btn.sm', {
            title: 'Open on stage and fire the sample prompt immediately',
            onclick: () => onOpenPlay && onOpenPlay(p, true),
          }, icon('zap', 12), 'Instant Play') : null)));
    }

    const inCrew = crewNames();
    const ags = (data.agents || []).filter((a) => cat === 'All' || (a.category || 'Custom') === cat || cat === 'Coding' && a.category === 'Code & Audit');
    if (!ags.length) agentsGrid.append(h('div.empty-note', null, 'No agent configs in this category yet. Click "+ Save new agent config" above!'));
    for (const a of ags) {
      const recruited = inCrew.has(String(a.name || '').trim().toLowerCase());
      const recBtn = h('button.btn.sm' + (recruited ? '' : '.brand'), {
        disabled: recruited,
        onclick: async () => {
          recBtn.disabled = true;
          try {
            const res = await post('/api/nirmana/favorites/recruit', { id: a.id });
            if (res.agent) upsert('agents', res.agent);
            toast(res.already ? `${a.name} is already in your Crew` : `${a.name} recruited to Talk & Watch!`, { tone: 'mint' });
            paint();
          } catch (e) { toast('Recruit failed', { body: e.message, tone: 'bad' }); recBtn.disabled = false; }
        },
      }, recruited ? '✓ In your Crew' : '+ Recruit to Talk');

      const delBtn = !a.curated ? h('button.btn.ghost.icon.sm', {
        title: 'Delete saved agent config',
        onclick: async () => {
          if (!confirm(`Delete agent config "${a.name}"?`)) return;
          try { await del('/api/nirmana/favorites/' + a.id); toast('Deleted', { body: a.name }); await refresh(); }
          catch (e) { toast('Failed', { body: e.message, tone: 'bad' }); }
        },
      }, icon('trash', 13)) : null;

      agentsGrid.append(h('article.ff-ag-card.card', { 'data-hue': a.hue || 'lilac' },
        h('div.ff-ag-h', null,
          h('div.ff-ag-orb', null, kingBadge(a.avatar || 'crown', 22)),
          h('div.ff-ag-id', null,
            h('div.ff-ag-name', null, a.name, h('span.nm-combo-tag' + (a.curated ? '' : '.mine'), null, a.model_role || 'deep')),
            h('div.ff-ag-role', null, a.role || '')),
          delBtn),
        h('p.ff-blurb', null, a.tagline || a.persona || ''),
        h('div.ff-card-foot', null, h('span.micro', null, a.category || 'Specialist'), recBtn)));
    }
  }

  function openNewAgentConfig() {
    let pickAv = 'crown', pickHue = 'lilac';
    const nameIn = h('input.input', { placeholder: 'e.g. Chanakya, Riya, SQL Wizard…' });
    const roleIn = h('input.input', { placeholder: 'e.g. Systems Architect, Quant Reviewer' });
    const catSel = h('select.input', null, ['Coding', 'Research', 'Decision', 'Launch & Story', 'Strategy', 'Learning', 'Custom'].map((c) => h('option', { value: c }, c)));
    const modelSel = h('select.input', null, [['deep', 'deep (GPU 0)'], ['reader', 'reader (GPU 1)']].map(([v, l]) => h('option', { value: v }, l)));
    const personaIn = h('textarea.input', { rows: 3, placeholder: 'System instructions / thinking style for this agent…' });
    const avGrid = h('div.ag-av-grid');
    const hueRow = h('div.ag-hue-row');
    const paintPick = () => {
      clear(avGrid);
      for (const av of ROYAL_AVATARS) {
        avGrid.append(h('button.ag-av-btn' + (pickAv === av.id ? '.on' : ''), {
          type: 'button', 'data-hue': pickHue,
          onclick: () => { pickAv = av.id; paintPick(); },
        }, kingBadge(av.id, 19), h('span', null, av.label)));
      }
      clear(hueRow);
      for (const hu of HUES) {
        hueRow.append(h('button.ag-hue-btn' + (pickHue === hu ? '.on' : ''), {
          type: 'button', 'data-hue': hu,
          onclick: () => { pickHue = hu; paintPick(); },
        }, kingBadge(pickAv, 13)));
      }
    };
    paintPick();
    const close = () => { modal.classList.add('closing'); setTimeout(() => modal.remove(), 180); };
    const saveBtn = h('button.btn.brand', {
      onclick: async () => {
        const name = nameIn.value.trim();
        if (!name) { nameIn.focus(); return; }
        saveBtn.disabled = true;
        try {
          await post('/api/nirmana/favorites', {
            kind: 'agent', name, role: roleIn.value.trim(), category: catSel.value,
            hue: pickHue, avatar: pickAv, model_role: modelSel.value,
            tagline: roleIn.value.trim(), persona: personaIn.value.trim(),
          });
          toast(`${name} saved to Fan Favourites!`, { tone: 'mint' });
          close();
          await refresh();
        } catch (e) { toast('Could not save', { body: e.message, tone: 'bad' }); saveBtn.disabled = false; }
      },
    }, 'Save to Fan Favourites');

    const modal = h('div.nm-sheet', { onclick: (e) => { if (e.target === modal) close(); } },
      h('div.nm-sheet-card.card.nm-combo-modal', { role: 'dialog', 'aria-label': 'Save Royal Agent Config' },
        h('div.nm-sheet-h', null,
          h('div', null, h('h2', null, 'New Fan-Favourite Agent Config'), h('p', null, 'Save a reusable royal specialist persona you can recruit onto any box in one tap.')),
          h('button.btn.ghost.icon', { onclick: close }, icon('x', 18))),
        h('div.nm-field', null, h('span.micro', null, 'Royal crest'), avGrid),
        h('div.nm-field', null, h('span.micro', null, 'Accent color'), hueRow),
        h('div.ag-row-2', null,
          h('label.nm-field', null, h('span.micro', null, 'Name'), nameIn),
          h('label.nm-field', null, h('span.micro', null, 'Role'), roleIn)),
        h('div.ag-row-2', null,
          h('label.nm-field', null, h('span.micro', null, 'Category'), catSel),
          h('label.nm-field', null, h('span.micro', null, 'Preferred model seat'), modelSel)),
        h('label.nm-field', null, h('span.micro', null, 'Persona / Instructions'), personaIn),
        h('div.nm-pd-go', null, h('button.btn.ghost', { onclick: close }, 'Cancel'), saveBtn)));
    document.body.append(modal);
    requestAnimationFrame(() => nameIn.focus());
  }

  async function refresh() {
    try { data = await get('/api/nirmana/favorites'); loaded = true; paint(); } catch { /* ignore */ }
  }

  return {
    show() { refresh(); },
    refresh,
  };
}
