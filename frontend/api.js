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

export function formatDateTime(value) {
  return value ? new Date(value).toLocaleString('ru-RU') : '–';
}
