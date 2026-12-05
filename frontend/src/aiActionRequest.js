import { decideAction, getAction, getPendingActions } from './api.js';

const recoveryKey = 'finspace.aiActionRecovery';
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
export function recoveryStore(storage) {
  if (storage === undefined) {
    try { storage = globalThis.sessionStorage; }
    catch { storage = { getItem: () => null, setItem: () => { throw new Error('Для безпечного відновлення дії потрібен доступ до сховища цієї вкладки.'); } }; }
  }
  return {
    read() {
      if (!storage) return [];
      try { const ids = JSON.parse(storage.getItem(recoveryKey) || '[]');
        return Array.isArray(ids) ? [...new Set(ids.filter((id) => typeof id === 'string' && uuid.test(id)))].slice(0, 20) : [];
      } catch { return []; }
    },
    write(ids) {
      if (!storage) throw new Error('Сховище recovery недоступне.');
      storage.setItem(recoveryKey, JSON.stringify(ids.slice(0, 20)));
    },
  };
}

export const emptyActions = () => ({ actions: [], busyId: null, loading: false, error: '', unknown: [] });
export const expiredAction = (action, now = Date.now()) => now >= Date.parse(action.expires_at);

// Controller owns synchronous admission; React disabled controls are only a UI aid.
export function createActionRequest({ decide = decideAction, get = getAction, list = getPendingActions,
  store = recoveryStore(), now = Date.now } = {}) {
  let state = emptyActions();
  let generation = 0;
  let active = null;
  const notified = new Set();
  const emit = (options) => options.onState?.(state);
  const merge = (rows) => {
    const map = new Map(state.actions.map((row) => [row.action_id, row]));
    for (const row of rows) {
      const previous = map.get(row.action_id);
      if (!previous || previous.status === 'pending' || row.status !== 'pending') map.set(row.action_id, row);
    }
    state = { ...state, actions: [...map.values()].slice(-40) };
  };
  const remember = (id) => { const ids = store.read();
    if (ids.length >= 20 && !ids.includes(id)) throw new Error('Спочатку відновіть стан попередніх дій.');
    try { store.write([...new Set([...ids, id])]); }
    catch { throw new Error('Не вдалося зберегти ID для recovery. Фінансовий запит не надсилався.'); }
  };
  const forget = (id) => { try { store.write(store.read().filter((item) => item !== id)); } catch { /* Safe: retained ID is recovered again. */ } };
  const success = (row, options) => {
    merge([row]);
    if (row.status === 'confirmed' && !notified.has(row.action_id)) {
      notified.add(row.action_id);
      // Dashboard refresh errors never change the authoritative action status.
      try { options.onConfirmed?.(row); } catch { state = { ...state, error: 'Дію підтверджено, але dashboard не вдалося оновити.' }; }
    }
  };
  const begin = (options) => {
    if (active || !options.password || options.pending || options.isCurrent?.() === false) return null;
    const controller = new AbortController();
    const identity = generation;
    active = controller;
    return { controller, current: () => active === controller && identity === generation && !controller.signal.aborted && options.isCurrent?.() !== false };
  };
  async function recover(id, options, token) {
    let row;
    try { row = await get(id, options.password, token.controller.signal); }
    catch (error) {
      if (!token.current()) return;
      if (error.status !== 404) throw error;
      forget(id);
      state = { ...state, actions: state.actions.filter((item) => item.action_id !== id),
        unknown: state.unknown.filter((item) => item !== id), error: 'Дія більше недоступна. Інші рішення можна відновити.' };
      return;
    }
    if (!token.current()) return;
    state = { ...state, error: '' };
    success(row, options);
    forget(id);
    state = { ...state, unknown: state.unknown.filter((item) => item !== id) };
  }
  return {
    cancel() { generation++; active?.abort(); active = null; state = emptyActions(); notified.clear(); },
    accept(rows, options) { if (options.isCurrent?.() === false) return; merge(rows); emit(options); },
    async load(options) {
      const token = begin(options); if (!token) return false;
      state = { ...state, loading: true, error: '' }; emit(options);
      try {
        const rows = await list(options.password, token.controller.signal);
        if (!token.current()) return false;
        merge(rows);
        for (const id of store.read()) {
          state = { ...state, unknown: [...new Set([...state.unknown, id])] };
          try { await recover(id, options, token); }
          catch (error) {
            if (!token.current()) return false;
            if (error.status === 401) throw error;
            state = { ...state, error: 'Не всі рішення відновлено. Перевірте невідомі дії окремо.' };
          }
          if (!token.current()) return false;
        }
      } catch (error) {
        if (!token.current()) return false;
        state = { ...state, error: error.message };
        if (error.status === 401) options.onUnauthorized?.();
      } finally {
        if (token.current()) { state = { ...state, loading: false }; emit(options); active = null; }
      }
      return true;
    },
    async run(action, operation, options) {
      if (!['confirm', 'cancel', 'recover'].includes(operation) ||
          (operation !== 'recover' && (action.status !== 'pending' || expiredAction(action, now()) || state.unknown.includes(action.action_id)))) return false;
      const token = begin(options); if (!token) return false;
      const id = action.action_id;
      state = { ...state, busyId: id, error: '' }; emit(options);
      try {
        if (operation === 'recover') await recover(id, options, token);
        else {
          remember(id); // Keep only UUID across reload; no payload or credentials.
          const row = await decide(id, operation, options.password, token.controller.signal);
          if (!token.current()) return false;
          success(row, options); forget(id);
        }
      } catch (error) {
        if (!token.current()) return false;
        state = { ...state, error: error.message };
        if (error.status === 401) options.onUnauthorized?.();
        else if (operation !== 'recover' && (error.outcomeUnknown || error.status === 409)) {
          state = { ...state, unknown: [...new Set([...state.unknown, id])] }; emit(options);
          try { await recover(id, options, token); }
          catch (readError) {
            if (token.current()) {
              state = { ...state, error: 'Результат невідомий. Перевірте стан цієї дії; не створюйте нову пропозицію.' };
              if (readError.status === 401) options.onUnauthorized?.();
            }
          }
        } else if (!error.outcomeUnknown && operation !== 'recover') forget(id);
      } finally {
        if (token.current()) { state = { ...state, busyId: null }; emit(options); active = null; }
      }
      return true;
    },
  };
}
