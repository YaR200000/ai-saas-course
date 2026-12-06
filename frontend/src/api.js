import { apiFetch as fetch } from './session.js';
const money = /^-?\d+\.\d{2}$/;
export const PAGE_SIZE = 20;

function validSummary(value) {
  return value && ['total_income', 'total_expense', 'balance'].every(
    (key) => typeof value[key] === 'string' && money.test(value[key]));
}

export function validCalendarDate(value) {
  if (typeof value !== 'string' || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value) || value.startsWith('0000')) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function validTransaction(row) {
  return row &&
    typeof row.id === 'string' && /^\d+$/.test(row.id) &&
    typeof row.created_at === 'string' && Number.isFinite(Date.parse(row.created_at)) &&
    ['income', 'expense'].includes(row.type) && validCalendarDate(row.date) &&
    typeof row.amount === 'string' && /^\d+\.\d{2}$/.test(row.amount) && !/^0+\.00$/.test(row.amount) &&
    typeof row.category === 'string' && typeof row.description === 'string' &&
    row.currency === 'UAH';
}

const validTransactions = (value) => Array.isArray(value) && value.every(validTransaction);

export class ApiError extends Error {
  constructor(message, status = 0, fieldErrors = {}, outcomeUnknown = false) {
    super(message);
    this.status = status;
    this.fieldErrors = fieldErrors;
    this.outcomeUnknown = outcomeUnknown;
  }
}

const chatUuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function validChatResponse(value, threadId = null) {
  return Boolean(value && !Array.isArray(value) && Object.keys(value).length === 3 &&
    Object.hasOwn(value, 'answer') && Object.hasOwn(value, 'thread_id') &&
    Array.isArray(value.actions) && value.actions.length <= 3 && value.actions.every(validAction) &&
    typeof value.answer === 'string' && value.answer.trim() && [...value.answer].length <= 8000 &&
    typeof value.thread_id === 'string' && chatUuid.test(value.thread_id) &&
    (!threadId || value.thread_id.toLowerCase() === threadId.toLowerCase()));
}

const actionCodes = {
  expired: 'Строк дії пропозиції минув. Потрібна нова пропозиція.',
  stale_transaction: 'Операція змінилася після створення пропозиції. Потрібна нова пропозиція.',
  target_unavailable: 'Цільова операція більше недоступна.',
  invalid_action_payload: 'Пропозиція не пройшла перевірку сервера.',
  action_conflict: 'Дія вже має кінцевий статус. Перевірте її стан.',
  action_not_found: 'Дія недоступна або не належить поточному власнику.',
};
const validTime = (value) => typeof value === 'string' && value.length <= 40 && Number.isFinite(Date.parse(value));
const actionText = (value, max) => typeof value === 'string' && value.trim().length > 0 && [...value].length <= max && !value.includes('\0');
const actionMoney = (value) => typeof value === 'string' && /^[0-9]{1,10}\.[0-9]{2}$/.test(value) && !/^0+\.00$/.test(value);
function validSnapshot(value) {
  return value && validTransactionId(value.id) && ['income', 'expense'].includes(value.type) && actionMoney(value.amount) &&
    validCalendarDate(value.date) && actionText(value.category, 100) && typeof value.description === 'string' &&
    [...value.description].length <= 2000 && typeof value.description_truncated === 'boolean' &&
    value.currency === 'UAH' && validTransactionId(value.version);
}
export function validAction(value) {
  if (!value || Array.isArray(value) || !chatUuid.test(value.action_id || '') || value.payload_version !== 1 ||
      !['pending', 'confirmed', 'cancelled', 'failed'].includes(value.status) ||
      !validTime(value.created_at) || !validTime(value.expires_at) || Date.parse(value.expires_at) <= Date.parse(value.created_at) ||
      (value.status === 'pending' ? value.resolved_at !== null : !validTime(value.resolved_at)) ||
      !(value.error_code === null || Object.hasOwn(actionCodes, value.error_code))) return false;
  const payload = value.payload;
  if (!payload || Array.isArray(payload) || !actionText(payload.category, 100)) return false;
  if (value.action_type === 'create_transaction') {
    if (Object.keys(payload).length !== 5 || !['income', 'expense'].includes(payload.type) || !actionMoney(payload.amount) ||
        !validCalendarDate(payload.date) || !actionText(payload.description, 2000) || value.before !== null) return false;
    if (value.status === 'confirmed' && (!validTransaction(value.result) ||
        ['type', 'amount', 'category', 'description', 'date'].some((key) => value.result[key] !== payload[key]))) return false;
  } else if (value.action_type === 'update_category') {
    if (Object.keys(payload).length !== 2 || !validTransactionId(payload.transaction_id) || !validSnapshot(value.before) ||
        value.before.id !== payload.transaction_id) return false;
    if (value.status === 'confirmed' && (!validSnapshot(value.result) || value.result.id !== payload.transaction_id ||
        value.result.category !== payload.category || BigInt(value.result.version) !== BigInt(value.before.version) + 1n)) return false;
  } else return false;
  return value.status === 'confirmed' || value.result === null;
}

export function actionErrorMessage(code) { return actionCodes[code] || 'Не вдалося виконати дію. Перевірте її стан.'; }

async function actionRequest(path, password, signal, operation = null) {
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  let timer;
  try {
    return await Promise.race([
      new Promise((_, reject) => {
        controller.signal.addEventListener('abort', () => reject(new ApiError('Час очікування минув. Перевірте стан дії.', 0, {}, Boolean(operation))), { once: true });
        timer = setTimeout(abort, 20000);
      }),
      (async () => {
        const response = await fetch(path, { method: operation ? 'POST' : 'GET', credentials: 'omit',
          cache: 'no-store', redirect: 'error', headers: { Authorization: `Bearer ${password}` }, signal: controller.signal });
        let data;
        try { data = await response.json(); } catch { /* Never expose raw response. */ }
        if (!response.ok) {
          const message = response.status === 401 ? 'Неправильний пароль. Увійдіть повторно.' :
            response.status === 403 ? 'Локальний захист відхилив запит.' : actionErrorMessage(data?.detail?.code);
          throw new ApiError(message, response.status, {}, Boolean(operation) && ![401, 403, 404, 409, 422].includes(response.status));
        }
        const list = path === '/api/ai/actions?status=pending';
        const valid = list ? Array.isArray(data) && data.length <= 20 && data.every((row) => validAction(row) && row.status === 'pending') :
          validAction(data) && path.split('/')[4]?.toLowerCase() === data.action_id.toLowerCase() &&
          (!operation || data.status === (operation === 'confirm' ? 'confirmed' : 'cancelled'));
        if (response.status !== 200 || !valid) throw new ApiError('Некоректна відповідь Actions API. Перевірте стан дії.', 0, {}, Boolean(operation));
        return data;
      })(),
    ]);
  } catch (error) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    if (error instanceof ApiError) throw error;
    throw new ApiError('З’єднання перервано. Перевірте стан дії.', 0, {}, Boolean(operation));
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', abort); }
}

export const getPendingActions = (password, signal) => actionRequest('/api/ai/actions?status=pending', password, signal);
export function getAction(id, password, signal) {
  if (typeof id !== 'string' || !chatUuid.test(id)) throw new ApiError('Некоректний ідентифікатор дії.', 422);
  return actionRequest(`/api/ai/actions/${id}`, password, signal);
}
export function decideAction(id, operation, password, signal) {
  if (typeof id !== 'string' || !chatUuid.test(id) || !['confirm', 'cancel'].includes(operation)) throw new ApiError('Некоректна дія.', 422);
  return actionRequest(`/api/ai/actions/${id}/${operation}`, password, signal, operation);
}

const chatErrors = {
  actions_unavailable: 'Не вдалося підтвердити збереження пропозицій. Перевірте список дій перед новим запитом.',
  pending_quota: 'Досягнуто межі пропозицій. Перевірте та опрацюйте наявні дії.',
  unauthorized: 'Неправильний пароль. Введіть його повторно.',
  forbidden: 'Локальний захист відхилив запит. Відкрийте dashboard за локальною адресою.',
  thread_not_found: 'Діалог недоступний або термін його пам’яті минув. Почніть новий діалог.',
  chat_busy: 'AI-асистент ще зайнятий попереднім запитом. Зачекайте й надішліть повідомлення вручну.',
  thread_busy: 'У цьому діалозі ще виконується запит. Зачекайте.',
  request_too_large: 'Повідомлення завелике для сервера. Скоротіть його.',
  context_limit: 'Досягнуто межі контексту. Почніть новий діалог.',
  invalid_request: 'Перевірте повідомлення: від 1 до 4000 символів.',
  invalid_message: 'Введіть непорожнє повідомлення до 4000 символів.',
  rate_limited: 'Надто багато повідомлень. Зачекайте перед наступним надсиланням.',
  provider_limited: 'Досягнуто ліміту AI-сервісу. Зачекайте перед наступним надсиланням.',
  thread_quota: 'Досягнуто квоти діалогів. Зачекайте, поки завершиться термін їхньої пам’яті.',
  authorization_unavailable: 'Адміністративний доступ не налаштований на сервері.',
  chat_unavailable: 'AI-асистент тимчасово недоступний або не налаштований на сервері.',
  model_unavailable: 'AI-сервіс тимчасово недоступний. Спробуйте пізніше вручну.',
  timeout: 'Час очікування AI вичерпано. Автоматичного повтору не буде.',
  request_timeout: 'Сервер не встиг отримати повідомлення. Спробуйте пізніше вручну.',
  cleanup_failed: 'Не вдалося завершити обслуговування пам’яті діалогу. Почніть новий діалог.',
  service_closing: 'Сервер завершує роботу. Спробуйте пізніше.',
  closed: 'AI-асистент завершує роботу. Спробуйте пізніше.',
  invalid_model: 'AI повернув непридатну відповідь. Спробуйте пізніше вручну.',
  answer_limit: 'Відповідь AI перевищила дозволений обсяг. Спробуйте коротше запитання.',
  model_budget: 'Досягнуто межі викликів AI для цього повідомлення. Спробуйте простіше запитання.',
  tool_budget: 'Досягнуто межі фінансових інструментів для цього повідомлення. Спробуйте простіше запитання.',
};

function chatFailure(status = 0, detail, retryHeader) {
  const code = status === 401 ? 'unauthorized' : status === 403 ? 'forbidden' :
    typeof detail?.code === 'string' && Object.hasOwn(chatErrors, detail.code) ? detail.code : 'chat_unavailable';
  const knownOutcome = typeof detail?.committed === 'boolean';
  const committed = knownOutcome && detail.committed;
  const error = new ApiError(chatErrors[code], status, {}, !knownOutcome);
  error.code = code;
  error.committed = committed;
  error.requiresNewDialogue = committed || !knownOutcome || ['thread_not_found', 'context_limit', 'cleanup_failed'].includes(code);
  if (committed) error.message += ' Повідомлення вже збережено сервером; не надсилайте його повторно.';
  else if (!knownOutcome && ![401, 403].includes(status)) error.message += ' Результат запиту невідомий; почніть новий діалог без повторного надсилання.';
  const retry = retryHeader && /^[0-9]{1,6}$/.test(retryHeader) ? Number(retryHeader) : null;
  error.retryAfter = retry && retry <= 172800 ? retry : null;
  if (error.retryAfter && status === 429) error.message += ` Зачекайте щонайменше ${error.retryAfter} с.`;
  return error;
}

export async function sendChatMessage(message, threadId, password, signal) {
  if (typeof message !== 'string' || !message.trim() || [...message].length > 4000 ||
      (threadId != null && (typeof threadId !== 'string' || !chatUuid.test(threadId)))) {
    throw chatFailure(422, { code: 'invalid_request', committed: false });
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  let timer;
  const deadline = new Promise((_, reject) => {
    controller.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
    // Server: up to 5 s body read + 90 s workflow/cleanup; no automatic retries.
    timer = setTimeout(abort, 100000);
  });
  try {
    return await Promise.race([deadline, (async () => {
      const response = await fetch('/api/ai/chat', {
        method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${password}` },
        body: JSON.stringify({ message, ...(threadId ? { thread_id: threadId } : {}) }), signal: controller.signal,
      });
      let data;
      try { data = await response.json(); } catch { /* Do not expose response bodies. */ }
      if (!response.ok) throw chatFailure(response.status, data?.detail, response.headers.get('Retry-After'));
      if (response.status !== 200 || !validChatResponse(data, threadId)) throw chatFailure();
      return data;
    })()]);
  } catch (error) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    if (controller.signal.aborted) {
      const timedOut = chatFailure();
      timedOut.message = 'Час очікування відповіді вичерпано. Результат невідомий; почніть новий діалог без повторного надсилання.';
      throw timedOut;
    }
    if (error instanceof ApiError) throw error;
    throw chatFailure();
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

const boundedText = (value, limit) => typeof value === 'string' && value.trim().length > 0 && [...value].length <= limit;
const nonnegativeMoney = (value) => typeof value === 'string' && value.length <= 100 && /^[0-9]+\.[0-9]{2}$/.test(value);
export function validAiAnalysis(value) {
  return value && validCalendarDate(value.period_start) && validCalendarDate(value.period_end) &&
    value.period_start <= value.period_end && value.currency === 'UAH' &&
    Number.isSafeInteger(value.transaction_count) && value.transaction_count >= 0 &&
    nonnegativeMoney(value.total_income) && nonnegativeMoney(value.total_expense) &&
    typeof value.balance === 'string' && value.balance.length <= 101 && money.test(value.balance) &&
    boundedText(value.summary, 1200) &&
    ['risks', 'advice'].every((key) => Array.isArray(value[key]) && value[key].length <= 5 && value[key].every((text) => boundedText(text, 500))) &&
    Array.isArray(value.top_expense_categories) && value.top_expense_categories.length <= 5 &&
    value.top_expense_categories.every((item) => item && boundedText(item.category, 100) &&
      nonnegativeMoney(item.amount) && typeof item.share_percent === 'string' &&
      /^(?:100\.00|[0-9]{1,2}\.[0-9]{2})$/.test(item.share_percent));
}

export async function analyzeTransactions(password, signal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  let timer;
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  signal?.addEventListener('abort', abort, { once: true });
  const deadline = new Promise((_, reject) => {
    controller.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
    // Backend permits 10 seconds for DB + up to 120 seconds for Gemini.
    timer = setTimeout(abort, 140000);
  });
  try {
    return await Promise.race([deadline, (async () => {
      const response = await fetch('/api/ai/analyze-transactions', {
        method: 'POST', headers: { Authorization: `Bearer ${password}` },
        credentials: 'omit', cache: 'no-store', redirect: 'error', signal: controller.signal,
      });
      if (!response.ok) {
        const messages = {
          401: 'Неправильний пароль. Введіть його повторно.',
          403: 'Локальний захист відхилив запит. Відкрийте панель за локальною адресою.',
          429: 'Досягнуто ліміту AI-запитів. Зачекайте перед наступною спробою.',
          502: 'AI повернув непридатну відповідь. Повторіть аналіз пізніше вручну.',
          503: 'AI-аналіз тимчасово недоступний або не налаштований на сервері.',
          504: 'Час очікування AI вичерпано. Повторіть спробу пізніше вручну.',
        };
        const raw = response.headers.get('Retry-After');
        const retryAfter = raw && /^[0-9]{1,6}$/.test(raw) ? Math.min(Number(raw), 172800) : null;
        const message = messages[response.status] || 'Не вдалося виконати AI-аналіз. Спробуйте пізніше.';
        throw new ApiError(message + (response.status === 429 && retryAfter ? ` Зачекайте щонайменше ${retryAfter} с.` : ''), response.status);
      }
      let data;
      try { data = await response.json(); } catch { throw new ApiError('AI API повернув некоректну відповідь.'); }
      if (response.status !== 200 || !validAiAnalysis(data)) throw new ApiError('Формат AI-аналізу не відповідає контракту сервера.');
      return data;
    })()]);
  } catch (error) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    if (controller.signal.aborted) throw new ApiError('Час очікування AI вичерпано. Запит міг бути врахований сервісом; повторіть його пізніше вручну.');
    if (error instanceof ApiError) throw error;
    throw new ApiError('Не вдалося з’єднатися з AI API. Повторіть спробу пізніше вручну.');
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

async function httpError(response, writing = false) {
  let data;
  try { data = await response.json(); } catch { /* Never expose raw response bodies. */ }
  const fields = {};
  if (response.status === 422 && Array.isArray(data?.detail)) {
    for (const item of data.detail) {
      if (['type', 'amount', 'category', 'description', 'date'].includes(item?.field)) {
        fields[item.field] = 'Перевірте значення цього поля.';
      }
    }
  }
  const disabled = response.status === 503 && data?.detail === 'Writing is disabled.';
  const messages = {
    401: 'Неправильний пароль. Введіть його повторно.',
    403: 'Локальний захист відхилив запит. Відкрийте dashboard за локальною адресою.',
    422: writing === 'delete' ? 'Некоректний ідентифікатор операції.' : 'Перевірте поля форми.',
    ...(writing === 'delete' ? { 404: 'Операція вже недоступна. Оновіть список.' } : {}),
  };
  const knownFailures = writing === 'delete' ? [401, 403, 404, 422] : [401, 403, 422];
  const unknown = Boolean(writing) && !knownFailures.includes(response.status) && !disabled;
  return new ApiError(disabled ? 'Адміністративний запис вимкнений на сервері.' :
    messages[response.status] || (writing === 'delete' ? 'Видалення не підтверджено. Перевірте список перед повторною дією.' : writing ? 'Збереження не підтверджено. Перевірте список операцій перед повторним надсиланням.' :
      'Не вдалося отримати дані API. Перевірте локальний backend.'), response.status, fields, unknown);
}

export function validTransactionId(id) {
  return typeof id === 'string' && /^[0-9]{1,19}$/.test(id) &&
    !/^0+$/.test(id) && (id.length < 19 || id <= '9223372036854775807');
}

export async function deleteTransaction(id, password) {
  if (!validTransactionId(id)) throw new ApiError('Некоректний ідентифікатор операції.', 422);
  const controller = new AbortController();
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new DOMException('DELETE deadline exceeded', 'AbortError'));
    }, 15000);
  });
  try {
    // The deadline includes body parsing. Race also bounds a stalled body reader
    // even if it does not promptly reject after the transport is aborted.
    await Promise.race([deadline, (async () => {
      const response = await fetch(`/api/transactions/${id}`, {
        method: 'DELETE', credentials: 'omit', redirect: 'error', cache: 'no-store',
        headers: { Authorization: `Bearer ${password}` }, signal: controller.signal,
      });
      if (response.status === 204) return;
      if (!response.ok) throw await httpError(response, 'delete');
      throw new ApiError('Відповідь сервера неоднозначна. Перевірте список перед повторною дією.', response.status, {}, true);
    })()]);
  } catch (error) {
    if (controller.signal.aborted) {
      throw new ApiError('Час очікування видалення вичерпано (15 секунд). Результат не підтверджено: спершу перевірте список операцій.', 0, {}, true);
    }
    if (error instanceof ApiError) throw error;
    throw new ApiError('З’єднання перервано. Видалення не підтверджено: спершу перевірте список операцій.', 0, {}, true);
  } finally {
    clearTimeout(timer);
  }
}

async function request(path, validate, signal, transform = (data) => data) {
  let response;
  try { response = await fetch(path, { signal, cache: 'no-store', credentials: 'omit' }); }
  catch (error) {
    if (signal?.aborted) throw error;
    throw new Error('Не вдалося з’єднатися з API. Перевірте локальний backend і спробуйте ще раз.');
  }
  if (!response.ok) throw await httpError(response);
  let data;
  try { data = await response.json(); }
  catch { throw new Error('API повернув некоректну відповідь. Спробуйте ще раз.'); }
  if (!validate(data)) throw new Error('Формат відповіді API не відповідає очікуваному.');
  return transform(data, response);
}

export async function createTransaction(payload, password) {
  let response;
  try {
    response = await fetch('/api/transactions', {
      method: 'POST', redirect: 'error', credentials: 'omit', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${password}` },
      body: JSON.stringify(payload),
    });
  } catch {
    throw new ApiError('З’єднання перервано. Результат невідомий: перевірте список операцій перед повторним надсиланням.', 0, {}, true);
  }
  if (!response.ok) throw await httpError(response, true);
  let data;
  try { data = await response.json(); } catch { /* A successful write may already exist. */ }
  if (response.status !== 201 || !validTransaction(data)) {
    throw new ApiError('Сервер не підтвердив коректну відповідь. Перевірте список операцій перед повторним надсиланням.', response.status, {}, true);
  }
  return data;
}

export function todayKyiv(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Kyiv', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now);
  const get = (name) => parts.find((part) => part.type === name).value;
  return `${get('year')}-${get('month')}-${get('day')}`;
}

export function formatCalendarDate(value) {
  if (!validCalendarDate(value)) return '—';
  const [year, month, day] = value.split('-');
  return `${day}.${month}.${year}`;
}

export const getSummary = (signal) => request('/api/summary', validSummary, signal);
export function getTransactionPage(page = 0, signal, type = 'all') {
  if (!Number.isSafeInteger(page) || page < 0) throw new Error('Некоректна сторінка.');
  if (!['all', 'income', 'expense'].includes(type)) throw new Error('Некоректний тип операцій.');
  return request(`/api/transactions?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}&type=${type}`,
    validTransactions, signal, (items, response) => {
      const raw = response.headers.get('X-Total-Count');
      if (raw === null || !/^[0-9]+$/.test(raw) || !Number.isSafeInteger(Number(raw))) {
        throw new Error('API повернув некоректну кількість операцій.');
      }
      return { items, total: Number(raw) };
    });
}

export function getTransactions(page = 0, signal) {
  if (!Number.isSafeInteger(page) || page < 0) throw new Error('Некоректна сторінка.');
  return request(`/api/transactions?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`, validTransactions, signal);
}

// Format decimal strings directly: never round financial data through Number.
export function formatMoney(value) {
  if (typeof value !== 'string' || !money.test(value)) return '—';
  const [whole, fraction] = value.split('.');
  const negative = whole.startsWith('-');
  const grouped = whole.replace('-', '').replace(/\B(?=(\d{3})+(?!\d))/g, '\u00a0');
  return `${negative ? '−' : ''}${grouped},${fraction}\u00a0₴`;
}

export function formatDate(value) {
  return new Intl.DateTimeFormat('uk-UA', {
    day: '2-digit', month: 'short', year: 'numeric', timeZone: 'Europe/Kyiv',
  }).format(new Date(value));
}
