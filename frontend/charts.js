// Графики ECharts и форматирование чисел.
import { onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';
import { lang } from '/static/lang.js';

// Цвета берутся у элемента, если у раздела своя тема
export function themeColors(el = document.documentElement) {
  const css = getComputedStyle(el);
  const v = (name) => css.getPropertyValue(name).trim();
  return { text: v('--text'), surface: v('--surface'), muted: v('--muted'), border: v('--border'), accent: v('--accent'), danger: v('--danger'), ok: v('--ok'), more: v('--more'), warn: v('--warn'), training: v('--training'), second: v('--second') || '#9fb3c8' };
}

// График создаётся при первой отрисовке и уничтожается вместе с компонентом. onSize – перерисовка, если настройки
// зависят от размера
export function useChart(elRef, onSize = null) {
  let chart = null;
  const onResize = () => {
    if (!chart) return;
    const el = chart.getDom();
    const changed = chart.getWidth() !== el.clientWidth || chart.getHeight() !== el.clientHeight;
    chart.resize();
    if (changed && onSize && el.clientWidth && el.clientHeight) onSize();
  };
  // Размер меняется не только вместе с окном: карточка растягивается до соседней, схема – до числа узлов
  const observer = new ResizeObserver(onResize);
  onMounted(() => window.addEventListener('resize', onResize));
  onUnmounted(() => { window.removeEventListener('resize', onResize); observer.disconnect(); chart && chart.dispose(); });
  const render = (option, events = {}) => {
    const el = elRef.value;
    if (!el || !window.echarts) return null;
    if (chart && chart.getDom() !== el) { observer.disconnect(); chart.dispose(); chart = null; }
    if (!chart) {
      chart = window.echarts.init(el);
      observer.observe(el);
      for (const [name, handler] of Object.entries(events)) chart.on(name, handler);
    } else {
      chart.dispatchAction({ type: 'hideTip' });  // подсказка прежнего рисунка
      if (chart.getWidth() !== el.clientWidth || chart.getHeight() !== el.clientHeight) chart.resize();
    }
    chart.setOption(option, true);
    return chart;
  };
  return render;
}

export function axisStyle(c) {
  return {
    axisLabel: { color: c.muted, formatter: (v) => (typeof v === 'number' ? v.toLocaleString('ru-RU') : v) },
    axisLine: { lineStyle: { color: c.border } },
    splitLine: { lineStyle: { color: c.border } },
    nameTextStyle: { color: c.muted },
  };
}

export const num = (v, digits = 0) => (v === null || v === undefined || Number.isNaN(Number(v)))
  ? '–' : Number(v).toLocaleString('ru-RU', { maximumFractionDigits: digits, minimumFractionDigits: 0 });

// Дробная часть отделяется запятой, в английском точкой
export const decimal = (text) => (lang === 'en' ? text : text.replace('.', ','));

export const percent = (v, digits = 1) => (v === null || v === undefined) ? '–' : `${decimal((Number(v) * 100).toFixed(digits))} %`;

// Место по порядку: «14-е место из 85»
export const place = (n, of) => (lang === 'en' ? `rank ${n}${of ? ` of ${of}` : ''}` : `${n}-е место${of ? ` из ${of}` : ''}`);

// Слово при числе: 1 запуск, 2 запуска, 5 запусков
export function word(n, one, few, many) {
  if (lang === 'en') return Math.abs(n) === 1 ? one : many;
  const a = Math.abs(n) % 100; const b = a % 10;
  return a > 10 && a < 20 ? many : b === 1 ? one : b > 1 && b < 5 ? few : many;
}
export const plural = (n, one, few, many) => `${num(n)} ${word(n, one, few, many)}`;

export function change(v) {
  if (v === null || v === undefined) return '–';
  const n = Number(v) * 100;
  return `${n > 0 ? '+' : n < 0 ? '−' : ''}${decimal(Math.abs(n).toFixed(1))} %`;
}

// Выигрыш модели словами: у ошибки знак читается наоборот
export function gain(v, than = '') {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '–';
  const n = Math.abs(Number(v) * 100);
  if (n < 0.05) return 'как у базовой';
  return `${v > 0 ? 'точнее' : 'хуже'}${than} на ${decimal(n.toFixed(1))} %`;
}

export function formatDate(value) {
  if (!value) return '–';
  const [y, m, d] = String(value).slice(0, 10).split('-');
  return `${d}.${m}.${y}`;
}

export const shortDate = (value) => formatDate(value).slice(0, 5);
// «сентябрь 2026» для месячных показателей
export const monthYear = (value) => new Date(`${String(value).slice(0, 10)}T00:00:00`).toLocaleDateString('ru-RU', { month: 'long', year: 'numeric' }).replace(/ г\.$/, '');

// Подписи оси времени. ECharts читает «2026-12-01» как полночь по местному времени, поэтому день берётся местный:
// через UTC восточнее Гринвича получался предыдущий
const MONTHS = ['янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];
const two = (n) => String(n).padStart(2, '0');
export const axisDay = (ms) => { const d = new Date(ms); return `${two(d.getDate())}.${two(d.getMonth() + 1)}`; };
export const axisMonth = (ms) => { const d = new Date(ms); return d.getMonth() ? MONTHS[d.getMonth()] : String(d.getFullYear()); };
// Из соседних подписей, которым не хватает места, остаётся одна. Отступы не дают им стоять вплотную
export const timeLabels = (color, formatter = axisDay) => ({ color, formatter, hideOverlap: true, padding: [0, 6] });

export function bytes(n) {
  if (n === null || n === undefined) return '–';
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let i = 0; let v = Number(n);
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${v.toLocaleString('ru-RU', { maximumFractionDigits: v < 10 && i ? 1 : 0 })} ${units[i]}`;
}

export function hours(h) {
  if (h === null || h === undefined) return '–';
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} мин`;
  if (h < 48) return `${Math.round(h)} ч`;
  return `${Math.round(h / 24)} дн.`;
}
