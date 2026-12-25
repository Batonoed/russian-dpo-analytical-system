// Обращения к API. Изменяющие запросы помечаются заголовком для защиты от CSRF.
import { lang, translated } from '/static/lang.js';
import { formatDateTime, moveCron, scheduleShift, serverOffset, zoneName } from '/static/time.js';
export { formatDateTime };

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// Полоса загрузки вверху экрана появляется, если ответа нет дольше 0,4 с. Пока открытая вкладка не получила первые
// данные, строки «записей нет» скрыты: до ответа сервера это ещё неизвестно
let pending = 0;
export function firstLoad() { document.body.classList.add('first-load'); }
function track(change) {
  pending += change;
  document.body.classList.toggle('loading', pending > 0);
  if (!pending) document.body.classList.remove('first-load');
}

export async function api(method, url, body) {
  track(1);
  try { return await request(method, url, body); } finally { track(-1); }
}

async function request(method, url, body) {
  const options = { method, headers: { 'X-Requested-With': 'dpo-monitor' }, credentials: 'same-origin' };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  const data = await translated(url, await response.json().catch(() => ({})));
  if (!response.ok) {
    // Сеанс истёк или завершён: приложение возвращается на экран входа
    if (response.status === 401 && !url.startsWith('/api/auth/')) window.dispatchEvent(new Event('dpo:signed-out'));
    let message = data.detail || `Ошибка ${response.status}`;
    if (Array.isArray(message)) message = 'Проверьте заполнение полей';
    throw new ApiError(response.status, message);
  }
  return data;
}

// Быстрая смена выбора: ответ на прежний запрос не должен перезаписать новый.
// const begin = latest(); … const actual = begin(); … if (!actual()) return;
export function latest() {
  let turn = 0;
  return () => { const mine = ++turn; return () => mine === turn; };
}

// Метка загрузки: время и дата ISO показываются как обычно, год – как есть
export function formatMark(value, source = '') {
  if (!value) return '–';
  // У рядов Росстата отметка – первый день последнего месяца или квартала с данными, как дата она читается неверно
  if (source === 'rosstat_labour') return new Date(`${value}T00:00:00`).toLocaleDateString('ru-RU', { month: 'long', year: 'numeric' }).replace(/ г\.$/, '');
  if (source === 'rosstat_vacant') {
    const quarter = Math.ceil(Number(value.slice(5, 7)) / 3);
    return lang === 'en' ? `Q${quarter} ${value.slice(0, 4)}` : `${quarter} квартал ${value.slice(0, 4)}`;
  }
  if (/^\d{4}-\d{2}-\d{2}T/.test(value)) return formatDateTime(value);
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value.split('-').reverse().join('.') : value;
}

// Расписание для формы: как часто, время, день. Программа считает его по часам компьютера, в форме время выбранное.
// Выражение, которое так не описать, остаётся своим (custom)
export function cronParts(expression) {
  const parts = { mode: 'none', time: '06:00', weekday: '1', day: 1, cron: expression || '' };
  if (!expression) return parts;
  const moved = moveCron(expression, scheduleShift());
  if (moved === null) return { ...parts, mode: 'custom' };
  const [minute, hour, day, month, weekday] = moved.split(' ');
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || month !== '*') return { ...parts, mode: 'custom' };
  parts.time = `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`;
  if (day === '*' && weekday === '*') return { ...parts, mode: 'daily' };
  if (day === '*' && weekday === '1-5') return { ...parts, mode: 'workdays' };
  if (day === '*' && /^[0-7]$/.test(weekday)) return { ...parts, mode: 'weekly', weekday: String(weekday % 7) };
  if (/^\d+$/.test(day) && weekday === '*') return { ...parts, mode: 'monthly', day: Number(day) };
  return { ...parts, mode: 'custom' };
}
// null – по часам компьютера запуск приходится на другой месяц
export function cronBuild(p) {
  if (p.mode === 'none') return '';
  if (p.mode === 'custom') return (p.cron || '').trim();
  const [hour, minute] = (p.time || '00:00').split(':').map(Number);
  return moveCron({ daily: `${minute} ${hour} * * *`, workdays: `${minute} ${hour} * * 1-5`, weekly: `${minute} ${hour} * * ${p.weekday}`,
                    monthly: `${minute} ${hour} ${p.day} * *` }[p.mode], -scheduleShift());
}

// Расписание словами. Сложные выражения показываются как есть
const WEEKDAYS = ['по воскресеньям', 'по понедельникам', 'по вторникам', 'по средам', 'по четвергам', 'по пятницам', 'по субботам'];
const FROM = ['с воскресенья', 'с понедельника', 'со вторника', 'со среды', 'с четверга', 'с пятницы', 'с субботы'];
const TO = ['воскресенье', 'понедельник', 'вторник', 'среду', 'четверг', 'пятницу', 'субботу'];
function describe(expression) {
  const [minute, hour, day, month, weekday] = String(expression || '').split(' ');
  if (!/^\d+$/.test(minute) || !/^\d+$/.test(hour) || month !== '*') return expression;
  const at = `в ${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`;
  if (day === '*' && weekday === '*') return `каждый день ${at}`;
  if (day === '*' && weekday === '1-5') return `по будням ${at}`;
  if (day === '*' && /^[0-7]$/.test(weekday)) return `${WEEKDAYS[weekday % 7]} ${at}`;
  if (day === '*' && /^[0-6]-[0-6]$/.test(weekday)) return `${FROM[weekday[0]]} по ${TO[weekday[2]]} ${at}`;
  if (/^\d+$/.test(day) && weekday === '*') return lang === 'en' ? `on day ${day} of the month ${at}` : `${day}-го числа ${at}`;
  return expression;
}
export function cronText(expression) {
  const moved = moveCron(expression, scheduleShift());
  return moved === null ? `${describe(expression)} (${zoneName(serverOffset.value)})` : describe(moved);
}
