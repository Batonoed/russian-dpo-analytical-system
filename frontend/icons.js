// Значки меню настроек. Рисуются линией цвета текста, поэтому подходят к обеим темам
import { h } from '/static/vendor/vue.esm-browser.prod.js';

// Шестерня из восьми зубцов
const gear = Array.from({ length: 8 }, (_, i) => [[6.9, -0.3], [9.3, -0.17], [9.3, 0.17], [6.9, 0.3]].map(([r, d]) => {
  const a = i * Math.PI / 4 + d;
  return `${(12 + r * Math.sin(a)).toFixed(2)} ${(12 - r * Math.cos(a)).toFixed(2)}`;
}).join('L')).join('L');

const ICONS = {
  settings: `<path d="M${gear}z"/><circle cx="12" cy="12" r="2.9"/>`,
  language: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.6 2.5 4 5.6 4 9s-1.4 6.5-4 9c-2.6-2.5-4-5.6-4-9s1.4-6.5 4-9z"/>',
  time: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.4 2"/>',
  password: '<circle cx="8" cy="15.7" r="4.3"/><path d="M11.1 12.6L20.2 3.5M16.2 7.5l3 3M13.2 10.5l2.1 2.1"/>',
  login: '<rect x="5" y="6" width="14" height="15" rx="2"/><path d="M10 6V3.4h4V6M8.4 18c.5-1.8 1.8-2.7 3.6-2.7s3.1.9 3.6 2.7"/><circle cx="12" cy="11.6" r="2.2"/>',
  logout: '<path d="M10 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4M16.5 16l4-4-4-4M20.5 12H10"/>',
  back: '<path d="M14.5 5.5L8 12l6.5 6.5"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
};

export const Icon = (props) => h('svg', { viewBox: '0 0 24 24', class: 'icon', 'aria-hidden': 'true', innerHTML: ICONS[props.name] });
Icon.props = ['name'];
