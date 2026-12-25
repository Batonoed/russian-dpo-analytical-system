// Время на экране. По умолчанию московское (UTC+3), выбор хранится в браузере и действует во всех разделах
import { ref } from '/static/vendor/vue.esm-browser.prod.js';

export const ZONES = [[2, 'Калининград'], [3, 'Москва'], [4, 'Самара'], [5, 'Екатеринбург'], [6, 'Омск'], [7, 'Красноярск'],
                      [8, 'Иркутск'], [9, 'Якутск'], [10, 'Владивосток'], [11, 'Магадан'], [12, 'Камчатка']];
const known = (value) => ZONES.some(([z]) => String(z) === value) ? Number(value) : 3;
const stored = () => { try { return localStorage.getItem('dpo.zone'); } catch { return null; } };

export const zone = ref(known(stored()));
export function setZone(value) {
  zone.value = value;
  try { localStorage.setItem('dpo.zone', value); } catch { /* выбор действует до закрытия страницы */ }
}
// Выбор, сделанный в соседней вкладке браузера, действует и здесь
window.addEventListener('storage', (e) => { if (e.key === 'dpo.zone') zone.value = known(e.newValue); });

// Часы компьютера, на котором работает программа, минуты от UTC. По ним идут расписания и системный журнал
export const serverOffset = ref(null);

export function zoneName(minutes) {
  const [h, m] = [Math.floor(Math.abs(minutes) / 60), Math.abs(minutes) % 60];
  return `UTC${minutes < 0 ? '−' : '+'}${h}${m ? ':' + String(m).padStart(2, '0') : ''}`;
}

const pad = (n) => String(n).padStart(2, '0');
// Дата и время без секунд: 13.12.2026 22:47
export function formatDateTime(value) {
  if (!value) return '–';
  const moment = new Date(value);
  if (Number.isNaN(moment.getTime())) return String(value);
  // Отметка без часового пояса показывается как записана
  const exact = value instanceof Date || typeof value === 'number' || /(Z|[+-]\d{2}:?\d{2})$/.test(value);
  const t = new Date(moment.getTime() + (exact ? zone.value * 36e5 : -moment.getTimezoneOffset() * 6e4));
  return `${pad(t.getUTCDate())}.${pad(t.getUTCMonth() + 1)}.${t.getUTCFullYear()} ${pad(t.getUTCHours())}:${pad(t.getUTCMinutes())}`;
}

// Сообщения сервера пишут время с пометкой МСК
export const withZone = (text) => String(text ?? '').replace(/(\d{2})\.(\d{2})\.(\d{4}) (\d{2}:\d{2}) МСК/g,
  (all, day, month, year, time) => formatDateTime(`${year}-${month}-${day}T${time}:00+03:00`));

// Строка системного журнала начинается временем по часам компьютера
export function logLine(line) {
  if (serverOffset.value === null) return line;
  return line.replace(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})/, (all, day, time) =>
    new Date(new Date(`${day}T${time}Z`).getTime() + zone.value * 36e5 - serverOffset.value * 6e4).toISOString().slice(0, 19).replace('T', ' '));
}

// Расписание cron в часах, сдвинутых на minutes. null – сдвиг переносит запуск на день, который так не записать
export function moveCron(expression, minutes) {
  if (!expression || !minutes) return expression;
  const [minute, hour, day, month, weekday] = expression.split(' ');
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || month !== '*') return null;
  const total = Number(hour) * 60 + Number(minute) + minutes;
  const days = Math.floor(total / 1440);
  const at = total - days * 1440;
  const time = `${at % 60} ${Math.floor(at / 60)}`;
  if (!days || (day === '*' && weekday === '*')) return `${time} ${day} * ${weekday}`;
  if (day === '*' && /^[0-7]$/.test(weekday)) return `${time} * * ${(Number(weekday) + days + 7) % 7}`;
  if (day === '*' && /^[0-6]-[0-6]$/.test(weekday)) {
    const [first, last] = weekday.split('-').map((d) => Number(d) + days);
    return first >= 0 && last <= 6 ? `${time} * * ${first}-${last}` : null;
  }
  const moved = Number(day) + days;
  return /^\d+$/.test(day) && weekday === '*' && moved >= 1 && moved <= 28 ? `${time} ${moved} * *` : null;
}
// Разница между выбранным временем и часами компьютера, минуты
export const scheduleShift = () => (serverOffset.value === null ? 0 : zone.value * 60 - serverOffset.value);
