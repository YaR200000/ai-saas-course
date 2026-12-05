import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { ApiError, validAction, validChatResponse, decideAction, getAction, getPendingActions } from '../src/api.js';
import { createActionRequest, expiredAction, recoveryStore } from '../src/aiActionRequest.js';

const original = globalThis.fetch;
afterEach(() => { globalThis.fetch = original; });
const id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const now = Date.parse('2026-12-05T10:00:00Z');
const snapshot = { id: '9007199254740993', type: 'expense', amount: '0.10', date: '2026-12-05',
  category: 'Стара', description: 'Кава <script>bad</script>', description_truncated: false, currency: 'UAH', version: '1' };
export const action = (kind = 'create_transaction') => ({ action_id: id, action_type: kind, status: 'pending', payload_version: 1,
  payload: kind === 'create_transaction' ? { type: 'income', amount: '123.45', category: 'Зарплата', description: 'Виплата', date: '2026-12-05' } :
    { transaction_id: snapshot.id, category: 'Нова' }, before: kind === 'create_transaction' ? null : snapshot,
  result: null, created_at: '2026-12-05T10:00:00Z', expires_at: '2026-12-05T10:30:00Z', resolved_at: null, error_code: null });
const terminal = (status = 'confirmed', row = action()) => ({ ...row, status, resolved_at: '2026-12-05T10:01:00Z',
  result: status !== 'confirmed' ? null : row.action_type === 'create_transaction' ?
    { id: snapshot.id, ...row.payload, created_at: row.created_at, currency: 'UAH' } : { ...snapshot, category: 'Нова', version: '2' } });
function storage() { let ids = []; return { read: () => [...ids], write: (value) => { ids = value; } }; }
function options() { const states = []; const refreshed = []; return { password: 'synthetic-admin', onState: (s) => states.push(s),
  onConfirmed: (row) => refreshed.push(row), isCurrent: () => true, states, refreshed }; }
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };

for (const kind of ['create_transaction', 'update_category']) test(`validates ${kind} server data and terminal result`, () => {
  assert.equal(validAction(action(kind)), true);
  assert.equal(validAction(terminal('confirmed', action(kind))), true);
  for (const patch of [{ payload_version: 2 }, { status: 'done' }, { action_id: 'bad' }, { expires_at: 'bad' }, { result: {} },
    { payload: { ...action(kind).payload, owner_id: 1 } }]) assert.equal(validAction({ ...action(kind), ...patch }), false);
});

test('Chat requires server actions and validates each card', () => {
  const chat = { answer: 'Текст не є фінансовим результатом', thread_id: id, actions: [action()] };
  assert.equal(validChatResponse(chat), true);
  assert.equal(validChatResponse({ ...chat, actions: [{}] }), false);
  const { actions, ...old } = chat; assert.equal(validChatResponse(old), false);
});

for (const operation of ['confirm', 'cancel']) test(`${operation} POST has Bearer and NO request body`, async () => {
  globalThis.fetch = async (url, settings) => {
    assert.equal(url, `/api/ai/actions/${id}/${operation}`);
    assert.equal(settings.method, 'POST'); assert.equal(settings.body, undefined);
    assert.equal(settings.headers.Authorization, 'Bearer synthetic-admin');
    assert.equal(settings.redirect, 'error'); assert.equal(settings.credentials, 'omit'); assert.equal(settings.cache, 'no-store');
    return Response.json(terminal(operation === 'confirm' ? 'confirmed' : 'cancelled'));
  };
  assert.equal((await decideAction(id, operation, 'synthetic-admin')).status, operation === 'confirm' ? 'confirmed' : 'cancelled');
});

test('GET recovery and pending list validate identity and bounds', async () => {
  globalThis.fetch = async (url, settings) => {
    assert.equal(settings.method, 'GET'); assert.equal(settings.body, undefined);
    return Response.json(url.includes('?') ? [action()] : terminal());
  };
  assert.equal((await getPendingActions('synthetic')).length, 1);
  assert.equal((await getAction(id, 'synthetic')).status, 'confirmed');
  globalThis.fetch = async () => Response.json({ ...terminal(), action_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb' });
  await assert.rejects(getAction(id, 'synthetic'));
});

test('API timeout bounds stalled body and marks decision unknown without retries', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] }); let count = 0;
  globalThis.fetch = async () => { count++; return { ok: true, status: 200, json: () => new Promise(() => {}) }; };
  const result = assert.rejects(decideAction(id, 'confirm', 'synthetic'), (e) => e.outcomeUnknown === true);
  t.mock.timers.tick(20001); await result; assert.equal(count, 1);
});

test('synchronous double-click guard and loading state; refresh after backend confirmation only', async () => {
  const wait = deferred(), o = options(); let calls = 0;
  const request = createActionRequest({ now: () => now, store: storage(), decide: async () => { calls++; return wait.promise; } });
  request.accept([action()], o);
  const first = request.run(action(), 'confirm', o);
  assert.equal(o.states.at(-1).busyId, id); assert.equal(o.refreshed.length, 0);
  assert.equal(await request.run(action(), 'cancel', o), false); assert.equal(calls, 1);
  wait.resolve(terminal()); await first;
  assert.equal(o.states.at(-1).actions[0].status, 'confirmed'); assert.equal(o.refreshed.length, 1);
  assert.equal(o.states.at(-1).busyId, null);
});

for (const operation of ['confirm', 'cancel']) test(`${operation} uncertain response automatically GETs same ID without repeating decision`, async () => {
  const o = options(), store = storage(); let decisions = 0, reads = 0;
  const status = operation === 'confirm' ? 'confirmed' : 'cancelled';
  const request = createActionRequest({ now: () => now, store,
    decide: async () => { decisions++; throw new ApiError('unknown', 0, {}, true); },
    get: async (actual) => { assert.equal(actual, id); reads++; return terminal(status); } });
  request.accept([action()], o); await request.run(action(), operation, o);
  assert.equal(decisions, 1); assert.equal(reads, 1); assert.equal(o.states.at(-1).actions[0].status, status);
  assert.deepEqual(store.read(), []);
});

test('failed recovery blocks another decision, keeps UUID and offers manual read', async () => {
  const o = options(), store = storage(); let reads = 0, decisions = 0;
  const request = createActionRequest({ now: () => now, store,
    decide: async () => { decisions++; throw new ApiError('unknown', 503, {}, true); },
    get: async () => { if (++reads === 1) throw new Error('offline'); return terminal(); } });
  request.accept([action()], o); await request.run(action(), 'confirm', o);
  assert.deepEqual(store.read(), [id]); assert.deepEqual(o.states.at(-1).unknown, [id]);
  assert.equal(await request.run(action(), 'confirm', o), false);
  await request.run(action(), 'recover', o); assert.equal(decisions, 1); assert.equal(o.refreshed.length, 1);
});

test('reload recovers stored decision UUID even when pending list is empty', async () => {
  const o = options(), store = storage(); store.write([id]);
  const request = createActionRequest({ now: () => now, store, list: async () => [], get: async () => terminal() });
  await request.load(o); assert.equal(o.states.at(-1).actions[0].status, 'confirmed'); assert.equal(o.refreshed.length, 1);
});

for (const status of ['confirmed', 'cancelled', 'failed', 'expired']) test(`${status} blocks financial requests`, async () => {
  const o = options(); let calls = 0;
  const row = status === 'expired' ? { ...action(), expires_at: '2026-12-05T09:59:00Z' } : terminal(status);
  const request = createActionRequest({ now: () => now, store: storage(), decide: async () => { calls++; } });
  assert.equal(await request.run(row, 'confirm', o), false); assert.equal(calls, 0);
  if (status === 'expired') assert.equal(expiredAction(row, now), true);
});

for (const response of ['success', 'unauthorized']) test(`logout/auth-generation suppresses stale ${response}`, async () => {
  const o = options(), wait = deferred(); let current = true, unauthorized = 0;
  o.isCurrent = () => current; o.onUnauthorized = () => unauthorized++;
  const request = createActionRequest({ now: () => now, store: storage(), decide: async () => wait.promise });
  const task = request.run(action(), 'confirm', o); current = false;
  if (response === 'success') wait.resolve(terminal()); else wait.reject(new ApiError('bad', 401));
  await task; assert.equal(o.refreshed.length, 0); assert.equal(unauthorized, 0);
  request.cancel();
});

test('refresh failure keeps confirmed financial state', async () => {
  const o = options(); o.onConfirmed = () => { throw new Error('refresh failed'); };
  const request = createActionRequest({ now: () => now, store: storage(), decide: async () => terminal() });
  request.accept([action()], o); await request.run(action(), 'confirm', o);
  assert.equal(o.states.at(-1).actions[0].status, 'confirmed'); assert.match(o.states.at(-1).error, /підтверджено/);
});

test('current 401 exits authorization once and never refreshes finances', async () => {
  const o = options(); let exits = 0; o.onUnauthorized = () => exits++;
  const request = createActionRequest({ now: () => now, store: storage(),
    decide: async () => { throw new ApiError('unauthorized', 401); } });
  await request.run(action(), 'confirm', o);
  assert.equal(exits, 1); assert.equal(o.refreshed.length, 0);
  request.cancel();
});

test('stale pending list cannot downgrade a confirmed action', async () => {
  const wait = deferred(), o = options();
  const request = createActionRequest({ now: () => now, store: storage(), list: async () => wait.promise });
  const task = request.load(o);
  request.accept([terminal()], o); wait.resolve([action()]); await task;
  assert.equal(o.states.at(-1).actions[0].status, 'confirmed');
});

for (const status of [404, 503]) test(`one unavailable recovery ID (${status}) does not block other IDs`, async () => {
  const o = options(), store = storage(); const missing = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
  store.write([missing, id]);
  const request = createActionRequest({ store, list: async () => [], get: async (key) => {
    if (key === missing) throw new ApiError('unavailable', status);
    return terminal();
  } });
  await request.load(o);
  assert.equal(o.refreshed.length, 1);
  assert.deepEqual(store.read(), status === 404 ? [] : [missing]);
  assert.equal(o.states.at(-1).loading, false);
});

test('storage retains only UUIDs; unavailable recovery storage prevents a write', async () => {
  let stored; const store = recoveryStore({ getItem: () => stored, setItem: (_, value) => { stored = value; } });
  store.write([id]); assert.deepEqual(store.read(), [id]); assert.doesNotMatch(stored, /password|amount|category/);
  const o = options(); let calls = 0;
  const request = createActionRequest({ now: () => now, store: { read: () => [], write: () => { throw new Error(); } }, decide: async () => { calls++; } });
  await request.run(action(), 'confirm', o); assert.equal(calls, 0);
});

test('both cards render authoritative data, safe text, expiry, terminal and loading states', async () => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] } });
  try {
    const { default: Card } = await vite.ssrLoadModule('/src/AiActionCard.jsx');
    const render = (row, props = {}) => renderToStaticMarkup(React.createElement(Card, { action: row, now, ...props }));
    assert.match(render(action()), /123,45/); assert.match(render(action()), /Дохід/);
    assert.match(render(action('update_category')), /9007199254740993/);
    assert.match(render(action('update_category')), /Стара/); assert.match(render(action('update_category')), /Нова/);
    assert.match(render(action('update_category')), /&lt;script&gt;/);
    assert.doesNotMatch(render(action('update_category')), /<script>/);
    assert.match(render(action(), { busy: true }), /aria-busy="true"/);
    assert.match(render(action(), { now: now + 1800000 }), /прострочена/);
    assert.match(render(terminal()), /Підтверджено/);
    const { default: Panel } = await vite.ssrLoadModule('/src/AiActionsPanel.jsx');
    assert.equal(renderToStaticMarkup(React.createElement(Panel, { password: '' })), '');
  } finally { await vite.close(); }
});
