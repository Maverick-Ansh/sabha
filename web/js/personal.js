// Personal tab of the Crew slide-over: the owner's personal agent (GET/PUT /api/personal, POST
// /api/personal/approvals/{id}; sabha/personal). Shows which connectors are on, where to switch each one on
// (most share the Alerts channels: the same Gmail app password sends alerts and the agent's mail), the owner's
// details, the calendar's private iCal link (write-only: the hub answers "(set)", never the link) and anything
// waiting for the owner's approval.
import { h, clear } from './dom.js';
import { get, post, api } from './api.js';
import { toast } from './notify.js';

const CONN = [
  ['email', 'Email', 'read, reply, send', 'Alerts › Email (a Gmail app password). Reading uses IMAP on the same account.'],
  ['calendar', 'Calendar', 'agenda, new events', 'Paste the private iCal link below. New events go out as email invitations, so Email too.'],
  ['telegram', 'Telegram', 'chat and voice notes', 'Alerts › Telegram. Then text or send a voice note to your bot.'],
  ['phone', 'Phone calls', 'two-way calls', 'Alerts › Phone call with provider twilio, plus your number below.'],
  ['telegram_call', 'Telegram call', 'one-way, free', 'Alerts › Phone call with provider telegram and your @username.'],
  ['voice', 'Voice', 'speaks and listens', 'Talk › voice setup installs Kokoro (speech) and Whisper (listening) on the box.'],
];
const OWNER = [['name', 'your name'], ['email', 'your email'], ['phone', 'your phone, +country code'], ['tz', 'time zone, e.g. Asia/Kolkata']];

export function renderPersonal(body, cleanup) {
  let alive = true;
  cleanup.push(() => { alive = false; });
  const conn = h('div.ps-conn');
  const you = h('div.al-grid');
  const cal = h('div.al-grid.ps-one');
  const waiting = h('div.r-list');
  body.append(
    h('p.bx-sub.al-lede', null, 'Your personal agent reads your mail and calendar, messages and calls you, and talks on Telegram. '
      + 'Anything that reaches only you runs at once; anything that reaches someone else waits here for your yes. '
      + 'Everything is entered in this app and stays on the box; secrets are never sent back to the browser.'),
    h('section.so-sec', null, h('h3.so-h', null, 'Connected'), conn),
    h('section.so-sec', null, h('h3.so-h', null, 'You'), you),
    h('section.so-sec', null, h('h3.so-h', null, 'Calendar'), cal),
    h('section.so-sec', null, h('h3.so-h', null, 'Waiting for you'), waiting));

  async function load() {
    let d;
    try { d = await get('/api/personal'); } catch (e) { clear(conn).appendChild(h('div.empty-note', null, e.message)); return; }
    if (!alive) return;
    const c = d.connectors || {}, s = d.settings || {}, o = d.owner || {};

    clear(conn);
    for (const [id, title, what, where] of CONN) {
      const on = !!(c[id] && c[id].ok);
      conn.appendChild(h('div.ps-row' + (on ? '.on' : ''), null,
        h('span.ps-dot'), h('div.ps-text', null, h('div', null, h('b', null, title), h('span.bx-sub', null, ' · ' + what)),
          on ? null : h('div.r-row-sub', null, where)),
        h('span', { class: 'fit fit-' + (on ? 'mint' : 'sun') }, on ? 'on' : 'off')));
    }

    clear(you);
    const ins = {};
    for (const [f, ph] of OWNER) {
      ins[f] = h('input.input', { type: f === 'email' ? 'email' : 'text', placeholder: ph, value: (s.owner || {})[f] || '', 'aria-label': ph, autocomplete: 'off' });
      if (!ins[f].value && o[f]) ins[f].placeholder = `${ph} (now ${o[f]}, from Alerts)`;
      you.appendChild(ins[f]);
    }
    you.appendChild(h('div.al-foot', null, h('span.spacer'), h('button.btn.sm.brand', { onclick: async () => {
      const owner = {};
      for (const [f] of OWNER) owner[f] = ins[f].value.trim();
      await save({ owner }, 'Your details saved');
    } }, 'Save')));

    clear(cal);
    const isSet = (s.calendar || {}).ics_url === '(set)';
    const ics = h('input.input.mono', { type: 'password', autocomplete: 'off', 'aria-label': 'private iCal link',
      placeholder: isSet ? 'set (paste to replace)' : 'Google Calendar › Settings › your calendar › Secret address in iCal format' });
    const imap = h('input.input', { type: 'text', autocomplete: 'off', 'aria-label': 'IMAP host',
      value: (s.mail || {}).imap_host || '', placeholder: 'IMAP host (empty = worked out from the SMTP host)' });
    cal.append(ics, imap, h('div.al-foot', null,
      isSet ? h('button.btn.sm.ghost', { onclick: () => save({ calendar: { ics_url: '' } }, 'Calendar link removed') }, 'Remove link') : null,
      h('span.spacer'),
      h('button.btn.sm.brand', { onclick: async () => {
        const b = { mail: { imap_host: imap.value.trim() } };
        if (ics.value.trim()) b.calendar = { ics_url: ics.value.trim() };
        await save(b, 'Saved');
      } }, 'Save')));

    clear(waiting);
    const pend = (d.approvals || []).filter((a) => a.status === 'pending');
    for (const a of pend) {
      waiting.appendChild(h('div.r-row', null, h('span.fit.fit-sun', null, a.tool.replace('_', ' ')),
        h('div.r-row-text', null, h('div', null, a.summary), h('div.r-row-sub', null, `${a.id} · ${new Date(a.created * 1000).toLocaleString()}`)),
        h('button.btn.sm.ghost', { onclick: () => decide(a, 'deny') }, 'Deny'),
        h('button.btn.sm.brand', { onclick: () => decide(a, 'approve') }, 'Approve')));
    }
    if (!pend.length) waiting.appendChild(h('div.r-row-sub', null, 'Nothing waiting. Emails, invitations and calls to other people land here first.'));
  }

  async function save(b, msg) {
    try { await api('PUT', '/api/personal', b); toast(msg, { tone: 'mint', timeout: 2500 }); load(); }
    catch (e) { toast('Not saved', { sub: e.message, tone: 'coral' }); }
  }
  async function decide(a, decision) {
    try { await post(`/api/personal/approvals/${a.id}`, { decision }); toast(decision === 'approve' ? 'Approved: running it' : 'Denied', { tone: 'mint', timeout: 3000 }); load(); }
    catch (e) { toast('Not done', { sub: e.message, tone: 'coral' }); }
  }

  const tick = setInterval(() => { if (alive) load(); }, 15000);
  cleanup.push(() => clearInterval(tick));
  load();
}
