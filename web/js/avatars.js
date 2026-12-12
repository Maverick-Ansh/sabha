// Cute little-king & royal mini-SVG badges for Sabha agents (replaces plain colored balls).
import { h } from './dom.js';

export const ROYAL_AVATARS = [
  { id: 'crown', label: 'Little King' },
  { id: 'tiara', label: 'Lotus Crown' },
  { id: 'knight', label: 'Little Knight' },
  { id: 'owl', label: 'Royal Owl' },
  { id: 'wizard', label: 'Star Wizard' },
  { id: 'tinker', label: 'Royal Builder' },
  { id: 'compass', label: 'Royal Scout' },
  { id: 'shield', label: 'Royal Crest' },
];

const BY_NAME = {
  lead: 'crown',
  scout: 'compass',
  critic: 'owl',
  builder: 'tinker',
  drafter: 'crown',
  judge: 'tiara',
  analyst: 'owl',
  challenger: 'knight',
};

export function avatarIdFor(agent) {
  if (!agent) return 'crown';
  if (agent.avatar && ROYAL_AVATARS.some((a) => a.id === agent.avatar)) return agent.avatar;
  const n = String(agent.name || '').trim().toLowerCase();
  if (BY_NAME[n]) return BY_NAME[n];
  const r = String(agent.role || '').trim().toLowerCase();
  if (BY_NAME[r]) return BY_NAME[r];
  let sum = 0;
  for (let i = 0; i < n.length; i++) sum += n.charCodeAt(i);
  return ROYAL_AVATARS[sum % ROYAL_AVATARS.length].id;
}

function shapes(id) {
  if (id === 'tiara') {
    return [
      h('path', { d: 'M4 17.5L6.5 9.5L12 13L17.5 9.5L20 17.5Z', fill: 'currentColor', 'fill-opacity': '.24', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linejoin': 'round' }),
      h('path', { d: 'M12 5.5L14.3 10.5L12 13L9.7 10.5Z', fill: 'currentColor' }),
      h('path', { d: 'M4.5 19.5H19.5', stroke: 'currentColor', 'stroke-width': '1.9', 'stroke-linecap': 'round' }),
      h('circle', { cx: '6.3', cy: '8.2', r: '1.2', fill: 'currentColor' }),
      h('circle', { cx: '17.7', cy: '8.2', r: '1.2', fill: 'currentColor' }),
    ];
  }
  if (id === 'knight') {
    return [
      h('path', { d: 'M9 4.5C11.5 3 15 3.5 16.5 5.5', stroke: 'currentColor', 'stroke-width': '1.8', 'stroke-linecap': 'round', fill: 'none' }),
      h('path', { d: 'M6 12.5C6 8.6 8.7 6 12 6C15.3 6 18 8.6 18 12.5V17.5C18 18.6 17.1 19.5 16 19.5H8C6.9 19.5 6 18.6 6 17.5Z', fill: 'currentColor', 'fill-opacity': '.22', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linejoin': 'round' }),
      h('path', { d: 'M8.5 12.8H15.5M12 11.2V16', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linecap': 'round' }),
    ];
  }
  if (id === 'owl') {
    return [
      h('path', { d: 'M7 7L9.5 5L12 6.8L14.5 5L17 7', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.6', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }),
      h('rect', { x: '5.5', y: '7.5', width: '13', height: '12', rx: '6', fill: 'currentColor', 'fill-opacity': '.22', stroke: 'currentColor', 'stroke-width': '1.7' }),
      h('circle', { cx: '9.6', cy: '12.6', r: '1.6', fill: 'currentColor' }),
      h('circle', { cx: '14.4', cy: '12.6', r: '1.6', fill: 'currentColor' }),
      h('path', { d: 'M11 15.2L12 16.6L13 15.2Z', fill: 'currentColor' }),
    ];
  }
  if (id === 'wizard') {
    return [
      h('path', { d: 'M5 17.8L11.6 4.8L18.5 17.8Z', fill: 'currentColor', 'fill-opacity': '.22', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linejoin': 'round' }),
      h('path', { d: 'M3.5 18.2Q12 20.5 20.5 18.2', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.8', 'stroke-linecap': 'round' }),
      h('circle', { cx: '12', cy: '13', r: '1.35', fill: 'currentColor' }),
      h('circle', { cx: '17.6', cy: '6.8', r: '1.1', fill: 'currentColor' }),
    ];
  }
  if (id === 'tinker') {
    return [
      h('path', { d: 'M6 9L9 6L12 8.2L15 6L18 9', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.6', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }),
      h('circle', { cx: '12', cy: '14', r: '4.5', fill: 'currentColor', 'fill-opacity': '.22', stroke: 'currentColor', 'stroke-width': '1.7' }),
      h('circle', { cx: '12', cy: '14', r: '1.7', fill: 'currentColor' }),
      h('path', { d: 'M12 8.4V9.5M12 18.5V19.6M6.4 14H7.5M16.5 14H17.6', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linecap': 'round' }),
    ];
  }
  if (id === 'compass') {
    return [
      h('circle', { cx: '12', cy: '12.5', r: '7.2', fill: 'currentColor', 'fill-opacity': '.18', stroke: 'currentColor', 'stroke-width': '1.6' }),
      h('path', { d: 'M12 7.5L13.7 11L17.2 12.5L13.7 14L12 17.5L10.3 14L6.8 12.5L10.3 11Z', fill: 'currentColor' }),
      h('circle', { cx: '12', cy: '3.6', r: '1.1', fill: 'currentColor' }),
    ];
  }
  if (id === 'shield') {
    return [
      h('path', { d: 'M12 4.2L18.5 6.8V12.2C18.5 16.2 15.8 18.9 12 20.2C8.2 18.9 5.5 16.2 5.5 12.2V6.8Z', fill: 'currentColor', 'fill-opacity': '.22', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linejoin': 'round' }),
      h('path', { d: 'M9 12.5L10.4 9.5L12 11.2L13.6 9.5L15 12.5Z', fill: 'currentColor' }),
    ];
  }
  // default: cute little King's Crown with 3 round jewel tips
  return [
    h('path', { d: 'M4.2 16.8L5.5 8.8L9.6 12.4L12 7.2L14.4 12.4L18.5 8.8L19.8 16.8Z', fill: 'currentColor', 'fill-opacity': '.28', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linejoin': 'round' }),
    h('path', { d: 'M5 19.3H19', stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round' }),
    h('circle', { cx: '5.3', cy: '7.4', r: '1.35', fill: 'currentColor' }),
    h('circle', { cx: '12', cy: '5.6', r: '1.5', fill: 'currentColor' }),
    h('circle', { cx: '18.7', cy: '7.4', r: '1.35', fill: 'currentColor' }),
  ];
}

export function kingBadge(agentOrId, size = 16) {
  const id = typeof agentOrId === 'string' ? agentOrId : avatarIdFor(agentOrId);
  return h('span.king-badge', { 'aria-hidden': 'true' },
    h('svg', { width: size, height: size, viewBox: '0 0 24 24', fill: 'none' }, shapes(id)));
}
