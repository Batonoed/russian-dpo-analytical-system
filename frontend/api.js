// Обращения к API. Изменяющие запросы помечаются заголовком для защиты от CSRF.
export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function api(method, url, body) {
  const options = { method, headers: { 'X-Requested-With': 'dpo-monitor' }, credentials: 'same-origin' };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    let message = data.detail || `Ошибка ${response.status}`;
    if (Array.isArray(message)) message = 'Проверьте заполнение полей';
    throw new ApiError(response.status, message);
  }
  return data;
}

// Дата и время без секунд: 13.12.2026 22:47
export function formatDateTime(value) {
  if (!value) return '–';
  return new Date(value).toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit' }).replace(',', '');
}

// Метка загрузки: время ISO показывается как дата, остальные метки (год, дата) как есть
export function formatMark(value) {
  if (!value) return '–';
  return /^\d{4}-\d{2}-\d{2}T/.test(value) ? formatDateTime(value) : value;
}
