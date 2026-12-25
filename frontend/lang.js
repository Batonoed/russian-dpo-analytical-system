// Язык интерфейса. Английские экраны сервер собирает из этих же файлов по словарю lang/en.json (адреса /static/en/),
// язык ставится до загрузки модулей в theme-init.js. Ответы сервера переводятся здесь по тому же словарю
export const LANGS = [['ru', 'Русский'], ['en', 'English']];
export const lang = document.documentElement.lang === 'en' ? 'en' : 'ru';

// Модули другого языка лежат по другим адресам, поэтому страница загружается заново. Адрес экрана сохраняется
export function setLang(value) {
  try { localStorage.setItem('dpo.lang', value); } catch { return; }
  if (value !== lang) location.reload();
}

let dictionary = null;
function load() {
  dictionary = dictionary || fetch('/static/lang/en.json').then((r) => r.json()).then(({ texts, answers, patterns, fields }) => ({
    texts: new Map(Object.entries({ ...texts, ...answers })),
    // Образец с подстановками: «Свод 1-ПК за {1} г. …». Начало до первой подстановки отсеивает неподходящие строки
    patterns: patterns.map(([from, to]) => ({ start: from.split('{')[0], to,
      rule: new RegExp(`^${from.replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\{\d\}/g, '([^]*?)')}$`) })),
    fields: new Set(fields),
  })).catch(() => { dictionary = null; return null; });
  return dictionary;
}

function phrase(text, { texts, patterns }) {
  const known = texts.get(text);
  if (known !== undefined) return known;
  for (const p of patterns) {
    const found = text.startsWith(p.start) && text.match(p.rule);
    if (found) return p.to.replace(/\{(\d)\}/g, (all, n) => phrase(found[n], { texts, patterns }));
  }
  // Сообщение из нескольких предложений или перечень названий: каждая часть переводится отдельно
  const word = (part, end) => {
    const whole = phrase(part, { texts, patterns });
    return whole === part && part.endsWith(end) ? phrase(part.slice(0, -1), { texts, patterns }) + end : whole;
  };
  const sentences = text.split(/(?<=[.!]) (?=[А-ЯЁ])/);
  if (sentences.length > 1) return sentences.map((s) => word(s, '.')).join(' ');
  const items = text.split(', ');
  if (items.length < 2) return text;
  const translations = items.map((s) => word(s, '…'));
  return translations.every((s, i) => s !== items[i]) ? translations.join(', ') : text;
}

// Переводятся только поля с текстами интерфейса из списка fields: названия профессий и содержимое таблиц остаются как есть
function walk(value, words, key) {
  if (typeof value === 'string') return words.fields.has(key) && /[а-яё]/i.test(value) ? phrase(value, words) : value;
  if (Array.isArray(value)) return value.map((item) => walk(item, words, key));
  if (value === null || typeof value !== 'object') return value;
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, walk(v, words, k)]));
}

export async function translated(url, data) {
  if (lang !== 'en') return data;
  const words = await load();
  if (!words) return data;
  // Строки таблиц показываются такими, какие они в базе
  if (/^\/api\/data\/tables\/./.test(url)) return { ...walk({ ...data, rows: undefined }, words, ''), rows: data.rows };
  return walk(data, words, '');
}
