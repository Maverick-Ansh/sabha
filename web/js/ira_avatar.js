// Ira's custom expressive small avatar face (crisp SVG from 18px tab icon up to 72px hero).
// States: 'idle' | 'listening' | 'thinking' | 'speaking' | 'dreaming'

let _uid = 0;

export function iraAvatar(size = 36, state = 'idle') {
  const id = `ira-av-${++_uid}`;
  const wrap = document.createElement('span');
  wrap.className = `ira-av ira-av-${state}`;
  wrap.style.width = `${size}px`;
  wrap.style.height = `${size}px`;
  wrap.dataset.state = state;
  wrap.setAttribute('aria-hidden', 'true');

  wrap.innerHTML = `<svg viewBox="0 0 64 64" width="${size}" height="${size}" fill="none" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <radialGradient id="${id}-bg" cx="35%" cy="28%" r="72%">
        <stop offset="0%" stop-color="#352452"/>
        <stop offset="65%" stop-color="#19132A"/>
        <stop offset="100%" stop-color="#0E0B18"/>
      </radialGradient>
      <linearGradient id="${id}-aura" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#F29CE0"/>
        <stop offset="52%" stop-color="#9A86FF"/>
        <stop offset="100%" stop-color="#F5C469"/>
      </linearGradient>
      <linearGradient id="${id}-face" x1="0.2" y1="0" x2="0.8" y2="1">
        <stop offset="0%" stop-color="#FFF5FB"/>
        <stop offset="100%" stop-color="#ECD9F8"/>
      </linearGradient>
      <linearGradient id="${id}-hair" x1="0.1" y1="0" x2="0.9" y2="1">
        <stop offset="0%" stop-color="#3B2B63"/>
        <stop offset="100%" stop-color="#1A1330"/>
      </linearGradient>
    </defs>

    <!-- outer luminous aura ring -->
    <circle class="ira-ring-pulse" cx="32" cy="32" r="29.5" stroke="url(#${id}-aura)" stroke-width="1.6" stroke-opacity="0.35"/>
    <circle cx="32" cy="32" r="27" fill="url(#${id}-bg)" stroke="url(#${id}-aura)" stroke-width="1.8"/>

    <!-- soft hair silhouette behind face -->
    <path d="M14.5 34C14.5 20.5 21.8 13.5 32 13.5C42.2 13.5 49.5 20.5 49.5 34C49.5 44.5 44.5 51.5 32 52.5C19.5 51.5 14.5 44.5 14.5 34Z" fill="url(#${id}-hair)"/>

    <!-- lotus-petal crownlet accent -->
    <g class="ira-crown" transform="translate(32 13.5)">
      <path d="M0 -6.2C2 -3.3 2.3 -0.6 0 1.4C-2.3 -0.6 -2 -3.3 0 -6.2Z" fill="url(#${id}-aura)"/>
      <path d="M-5.8 -2.8C-3 -2.2 -1.2 -0.6 0 1.4C-2.8 1.2 -4.9 -0.3 -5.8 -2.8Z" fill="#E58AD0" opacity="0.85"/>
      <path d="M5.8 -2.8C3 -2.2 1.2 -0.6 0 1.4C2.8 1.2 4.9 -0.3 5.8 -2.8Z" fill="#8B7CF6" opacity="0.85"/>
      <circle cx="0" cy="-0.4" r="1.2" fill="#F5C469"/>
    </g>

    <!-- face contour -->
    <ellipse cx="32" cy="35" rx="14.2" ry="13.2" fill="url(#${id}-face)"/>

    <!-- sleek soft bangs framing forehead -->
    <path d="M17.5 31.5C18.5 22.8 24.5 19.5 32 19.5C39.5 19.5 45.5 22.8 46.5 31.5C43.2 26.8 39.2 24.8 34.4 24.4C33 26.4 31 27.1 28.8 24.5C24.4 25.1 20.6 27.1 17.5 31.5Z" fill="url(#${id}-hair)"/>

    <!-- tiny forehead lotus gem -->
    <circle cx="32" cy="27.2" r="1.15" fill="#9A86FF"/>

    <!-- warm rosy cheeks -->
    <ellipse cx="22.4" cy="37.8" rx="2.7" ry="1.5" fill="#F28BC2" opacity="0.48"/>
    <ellipse cx="41.6" cy="37.8" rx="2.7" ry="1.5" fill="#F28BC2" opacity="0.48"/>

    <!-- open expressive eyes (hidden while dreaming) -->
    <g class="ira-eyes-open">
      <ellipse cx="26" cy="34.2" rx="2.5" ry="2.9" fill="#1D1536"/>
      <ellipse cx="38" cy="34.2" rx="2.5" ry="2.9" fill="#1D1536"/>
      <circle cx="26.9" cy="33.1" r="0.95" fill="#FFFFFF"/>
      <circle cx="38.9" cy="33.1" r="0.95" fill="#FFFFFF"/>
      <circle cx="25.2" cy="35.3" r="0.55" fill="#C4B5FD" opacity="0.85"/>
      <circle cx="37.2" cy="35.3" r="0.55" fill="#C4B5FD" opacity="0.85"/>
    </g>

    <!-- resting crescent eyes (shown while dreaming) -->
    <g class="ira-eyes-sleep">
      <path d="M23.4 34.4Q26 36.4 28.6 34.4" stroke="#2D2152" stroke-width="1.8" stroke-linecap="round"/>
      <path d="M35.4 34.4Q38 36.4 40.6 34.4" stroke="#2D2152" stroke-width="1.8" stroke-linecap="round"/>
    </g>

    <!-- gentle smile & speaking pulse -->
    <path class="ira-mouth-idle" d="M28.6 40.6Q32 43.3 35.4 40.6" stroke="#452E6E" stroke-width="1.7" stroke-linecap="round"/>
    <ellipse class="ira-mouth-speak" cx="32" cy="41.2" rx="3.1" ry="2.2" fill="#8B7CF6"/>

    <!-- thinking / dreaming orbiting star spark -->
    <g class="ira-orbit-spark">
      <circle cx="53" cy="20" r="2.1" fill="#F5C469"/>
      <circle cx="11" cy="24" r="1.4" fill="#F29CE0"/>
    </g>
  </svg>`;

  wrap.setState = (next) => {
    const s = next || 'idle';
    wrap.dataset.state = s;
    wrap.className = `ira-av ira-av-${s}`;
  };
  return wrap;
}
