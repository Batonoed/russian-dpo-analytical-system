// Адрес экрана: #/вкладка?territory=34&weeks=26. Обновление страницы, «назад» и ссылка коллеге открывают то же самое.
// Просмотр без входа живёт по адресу #guest и сюда не относится.
export function readRoute() {
  const found = /^#\/([\w-]+)(?:\?(.*))?$/.exec(location.hash);
  return found ? { tab: found[1], query: Object.fromEntries(new URLSearchParams(found[2] || '')) } : { tab: '', query: {} };
}

// Смена вкладки – новая запись в истории браузера, смена параметров внутри вкладки – замена текущей
export function writeRoute(tab, query = {}, push = false) {
  const values = Object.entries(query).filter(([, v]) => v !== null && v !== undefined && v !== '');
  const hash = `#/${tab}` + (values.length ? '?' + new URLSearchParams(values) : '');
  if (hash === location.hash) return;
  history[push ? 'pushState' : 'replaceState'](null, '', hash);
}

// Параметр вкладки: из адреса, иначе сохранённый в браузере, иначе значение по умолчанию
export function initial(tab, name, storageKey, fallback) {
  const route = readRoute();
  if (route.tab === tab && route.query[name]) return route.query[name];
  if (!storageKey) return fallback;
  try { return localStorage.getItem(storageKey) || fallback; } catch { return fallback; }
}
