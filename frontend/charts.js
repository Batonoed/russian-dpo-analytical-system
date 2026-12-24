// Графики ECharts и форматирование чисел.
import { onMounted, onUnmounted } from '/static/vendor/vue.esm-browser.prod.js';

// Цвета берутся у элемента, если у раздела своя тема
export function themeColors(el = document.documentElement) {
  const css = getComputedStyle(el);
  const v = (name) => css.getPropertyValue(name).trim();
  return { text: v('--text'), surface: v('--surface'), muted: v('--muted'), border: v('--border'), accent: v('--accent'), danger: v('--danger'), ok: v('--ok'), warn: v('--warn') || '#b7791f', second: v('--second') || '#9fb3c8' };
}

// График создаётся при первой отрисовке и уничтожается вместе с компонентом
export function useChart(elRef) {
  let chart = null;
  const onResize = () => chart && chart.resize();
  onMounted(() => window.addEventListener('resize', onResize));
  onUnmounted(() => { window.removeEventListener('resize', onResize); chart && chart.dispose(); });
  const render = (option, events = {}) => {
    if (!elRef.value || !window.echarts) return null;
    if (!chart) {
      chart = window.echarts.init(elRef.value);
      for (const [name, handler] of Object.entries(events)) chart.on(name, handler);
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

export const percent = (v, digits = 1) => (v === null || v === undefined) ? '–' : `${(Number(v) * 100).toFixed(digits).replace('.', ',')} %`;

export function change(v) {
  if (v === null || v === undefined) return '–';
  const n = Number(v) * 100;
  return `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n).toFixed(1).replace('.', ',')} %`;
}

export function formatDate(value) {
  if (!value) return '–';
  const [y, m, d] = String(value).slice(0, 10).split('-');
  return `${d}.${m}.${y}`;
}

export const shortDate = (value) => formatDate(value).slice(0, 5);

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
