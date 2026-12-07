let production = false;
let csrf = null;
let generation = 0;
let expired = () => {};

export function configureSession(value, onExpired) {
  production = value.mode === 'production';
  csrf = value.csrf;
  generation += 1;
  expired = onExpired;
}

export function apiFetch(path, options = {}) {
  if (!production) return globalThis.fetch(path, options);
  return productionFetch(path, options);
}

async function productionFetch(path, options) {
  const current = generation;
  const headers = new Headers(options.headers);
  headers.delete('authorization');
  if (!['GET', 'HEAD'].includes(options.method || 'GET')) headers.set('X-CSRF-Token', csrf || '');
  const response = await globalThis.fetch(path, { ...options, headers, credentials: 'same-origin', redirect: 'error' });
  if (current !== generation) throw new DOMException('Session changed', 'AbortError');
  if (response.status === 401) {
    csrf = null;
    generation += 1;
    expired();
  }
  return response;
}

export async function authRequest(path, options = {}) {
  const response = await globalThis.fetch(`/api/auth/${path}`, {
    ...options, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': path === 'login' ? 'login' : csrf || '' },
  });
  if (!response.ok) throw new Error(response.status === 429 ? 'Забагато спроб. Зачекайте п’ять хвилин.' :
    response.status === 401 ? 'Неправильні облікові дані або сесія завершилась.' : 'Запит відхилено. Оновіть сторінку.');
  return response.json();
}
