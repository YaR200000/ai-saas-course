import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { ApiError, sendChatMessage, validChatResponse } from '../src/api.js';
import { createChatRequest } from '../src/aiChatRequest.js';

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });
const uuid = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const other = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const result = { answer: 'За записами витрати — 123.45 UAH.\nПеревірте період.', thread_id: uuid, actions: [] };
const deferred = () => { let resolve; let reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { resolve, reject, promise }; };

test('chat POST sends only message and optional backend UUID with per-request Bearer', async () => {
  const bodies = [];
  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/api/ai/chat');
    assert.equal(options.method, 'POST');
    assert.deepEqual(options.headers, { 'Content-Type': 'application/json', Authorization: 'Bearer synthetic-admin' });
    assert.equal(options.credentials, 'omit');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.redirect, 'error');
    assert.ok(options.signal instanceof AbortSignal);
    bodies.push(JSON.parse(options.body));
    return Response.json(result);
  };
  assert.deepEqual(await sendChatMessage('Привіт', null, 'synthetic-admin'), result);
  await sendChatMessage('Продовжуємо', uuid, 'synthetic-admin');
  assert.deepEqual(bodies, [{ message: 'Привіт' }, { message: 'Продовжуємо', thread_id: uuid }]);
});

test('response contract rejects missing/extra fields, wrong types, blank/oversized answers and UUID changes', () => {
  assert.equal(validChatResponse(result), true);
  assert.equal(validChatResponse({ ...result, answer: '😀'.repeat(8000) }), true);
  for (const data of [null, [], {}, { ...result, owner_id: 1 }, { answer: 'x' },
    { ...result, answer: 123 }, { ...result, answer: ' ' }, { ...result, answer: 'x'.repeat(8001) },
    { ...result, thread_id: 'not-a-uuid' }, { ...result, thread_id: null }]) {
    assert.equal(validChatResponse(data), false);
  }
  assert.equal(validChatResponse(result, uuid), true);
  assert.equal(validChatResponse(result, other), false);
});

test('input validation counts Unicode characters, rejects blanks and excess length before fetch', async () => {
  let calls = 0;
  globalThis.fetch = async () => { calls++; return Response.json(result); };
  for (const message of ['', '  ', null, 123, 'x'.repeat(4001)]) {
    await assert.rejects(sendChatMessage(message, null, 'synthetic-admin'), (error) => error.status === 422);
  }
  await assert.rejects(sendChatMessage('x', 'bad-id', 'synthetic-admin'));
  assert.equal(calls, 0);
  await sendChatMessage('😀'.repeat(4000), null, 'synthetic-admin');
  assert.equal(calls, 1);
});

for (const [status, code] of [[401, 'unauthorized'], [403, 'forbidden'], [404, 'thread_not_found'],
  [408, 'request_timeout'], [409, 'chat_busy'], [413, 'context_limit'], [422, 'invalid_request'],
  [429, 'provider_limited'], [502, 'invalid_model'], [503, 'chat_unavailable'], [504, 'timeout']]) {
  test(`safe HTTP ${status}/${code}, no retries or raw provider errors`, async () => {
    let calls = 0;
    globalThis.fetch = async () => {
      calls++;
      return Response.json({ detail: { code, committed: false, secret: 'private-provider-data' } },
        { status, headers: { 'Retry-After': '60' } });
    };
    await assert.rejects(sendChatMessage('x', null, 'synthetic-admin'), (error) => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, status);
      assert.equal(error.code, code);
      assert.equal(error.requiresNewDialogue, ['thread_not_found', 'context_limit'].includes(code));
      assert.doesNotMatch(error.message, /private-provider-data/);
      if (status === 429) assert.match(error.message, /60 с/);
      return true;
    });
    assert.equal(calls, 1);
  });
}

test('committed cleanup failure requires a new dialogue and explicitly warns against resending', async () => {
  globalThis.fetch = async () => Response.json({ detail: { code: 'cleanup_failed', committed: true } }, { status: 503 });
  await assert.rejects(sendChatMessage('x', uuid, 'synthetic-admin'), (error) => {
    assert.equal(error.committed, true);
    assert.equal(error.requiresNewDialogue, true);
    assert.match(error.message, /вже збережено/);
    return true;
  });
});

test('malformed success, changed continuation UUID, invalid JSON and network errors fail closed', async () => {
  for (const body of [{ ...result, thread_id: other }, { answer: '<script>secret</script>' }]) {
    globalThis.fetch = async () => Response.json(body);
    await assert.rejects(sendChatMessage('x', uuid, 'synthetic-admin'), (error) => error.outcomeUnknown && error.requiresNewDialogue);
  }
  globalThis.fetch = async () => new Response('private-invalid-json');
  await assert.rejects(sendChatMessage('x', null, 'synthetic-admin'), (error) => !error.message.includes('private-invalid-json') && error.requiresNewDialogue);
  globalThis.fetch = async () => { throw new Error('private-network-error'); };
  await assert.rejects(sendChatMessage('x', null, 'synthetic-admin'), (error) => !error.message.includes('private-network-error') && error.outcomeUnknown);
});

test('Retry-After is validated, never displayed verbatim', async () => {
  for (const raw of ['<script>secret</script>', '-1', '0', '9999999999']) {
    globalThis.fetch = async () => Response.json({ detail: { code: 'rate_limited', committed: false } },
      { status: 429, headers: { 'Retry-After': raw } });
    await assert.rejects(sendChatMessage('x', null, 'synthetic-admin'), (error) => error.retryAfter === null && !error.message.includes(raw));
  }
});

test('deadline bounds stalled response JSON even if transport ignores abort', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let signal; let calls = 0;
  globalThis.fetch = async (_, options) => {
    calls++; signal = options.signal;
    return { status: 200, ok: true, json: () => new Promise(() => {}) };
  };
  const pending = sendChatMessage('x', null, 'synthetic-admin');
  const checked = assert.rejects(pending, (error) => error.requiresNewDialogue && /Час очікування/.test(error.message));
  await Promise.resolve();
  t.mock.timers.tick(100000);
  await checked;
  assert.equal(signal.aborted, true);
  assert.equal(calls, 1);
});

test('caller abort and pre-aborted signal cause no late state or automatic retry', async () => {
  const controller = new AbortController();
  let calls = 0; let signal;
  globalThis.fetch = async (_, options) => { calls++; signal = options.signal; return new Promise(() => {}); };
  const pending = sendChatMessage('x', null, 'synthetic-admin', controller.signal);
  const checked = assert.rejects(pending, { name: 'AbortError' });
  controller.abort();
  await checked;
  assert.equal(signal.aborted, true);
  await assert.rejects(sendChatMessage('x', null, 'synthetic-admin', controller.signal), { name: 'AbortError' });
  assert.equal(calls, 1);
});

test('controller is manual, prevents double submit synchronously and continues only with returned UUID', async () => {
  const response = deferred(); const seen = []; const states = [];
  const request = createChatRequest(async (...args) => { seen.push(args); return seen.length === 1 ? response.promise : result; });
  const options = { password: 'synthetic-admin', message: 'Перше', onState: (state) => states.push(state) };
  assert.equal(seen.length, 0);
  assert.equal(await request.start({ ...options, password: '' }), false);
  assert.equal(await request.start({ ...options, pending: true }), false);
  const first = request.start(options);
  assert.equal(await request.start(options), false);
  assert.equal(seen.length, 1);
  assert.equal(seen[0][1], null);
  response.resolve(result); await first;
  assert.equal(states.at(-1).messages.length, 2);
  await request.start({ ...options, message: 'Друге' });
  assert.equal(seen[1][1], uuid);
  assert.equal(states.at(-1).messages.length, 4);
});

for (const staleStatus of [200, 401]) test(`new dialogue ignores stale ${staleStatus} while a new request is active`, async () => {
  const old = deferred(); const fresh = deferred(); const states = []; let exits = 0; let calls = 0;
  const request = createChatRequest(async () => (++calls === 1 ? old.promise : fresh.promise));
  const options = { password: 'synthetic-admin', message: 'Перше', onState: (state) => states.push(state), onUnauthorized() { exits++; } };
  const first = request.start(options);
  request.reset(options.onState);
  assert.deepEqual(states.at(-1).messages, []);
  assert.equal(states.at(-1).threadId, null);
  const second = request.start({ ...options, message: 'Нове' });
  if (staleStatus === 401) old.reject(Object.assign(new Error('unauthorized'), { status: 401 }));
  else old.resolve(result);
  await first;
  assert.equal(exits, 0);
  assert.equal(states.at(-1).status, 'loading');
  assert.equal(await request.start(options), false); // Old finally must not release the new lock.
  fresh.resolve({ answer: 'Новий діалог', thread_id: other }); await second;
  assert.equal(states.at(-1).threadId, other);
  assert.deepEqual(states.at(-1).messages.map((m) => m.text), ['Нове', 'Новий діалог']);
});

test('credential generation suppresses stale 401 before effect cleanup, including A → B → A', async () => {
  const response = deferred(); const states = []; let exits = 0; let credentialGeneration = 1;
  const request = createChatRequest(async () => response.promise);
  const pending = request.start({ password: 'synthetic-A', message: 'x', onState: (state) => states.push(state),
    isCurrent: () => credentialGeneration === 1, onUnauthorized() { exits++; } });
  credentialGeneration = 3;
  response.reject(Object.assign(new Error('unauthorized'), { status: 401 }));
  await pending;
  assert.equal(exits, 0);
  assert.equal(states.length, 1);
});

test('current 401 notifies authorization once; unmount cancellation prevents any late updates', async () => {
  const states = []; let exits = 0;
  const request = createChatRequest(async () => { throw Object.assign(new Error('wrong password'), { status: 401 }); });
  const options = { password: 'synthetic-admin', message: 'x', onState: (state) => states.push(state), onUnauthorized() { exits++; } };
  await request.start(options);
  assert.equal(exits, 1);
  const response = deferred();
  const mounted = createChatRequest(async () => response.promise);
  const pending = mounted.start(options);
  const count = states.length;
  mounted.cancel();
  response.resolve(result); await pending;
  assert.equal(states.length, count);
});

test('uncertain outcome blocks further sends until explicit new dialogue; local history is bounded', async () => {
  let calls = 0; const states = [];
  const request = createChatRequest(async () => { calls++; throw Object.assign(new Error('unknown'), { requiresNewDialogue: true }); });
  const options = { password: 'synthetic-admin', message: 'x', onState: (state) => states.push(state) };
  await request.start(options);
  assert.equal(await request.start(options), false);
  assert.equal(calls, 1);
  request.reset(options.onState);
  await request.start(options);
  assert.equal(calls, 2);
  const successful = createChatRequest(async () => result);
  for (let i = 0; i < 30; i++) await successful.start({ ...options, message: String(i) });
  assert.equal(states.at(-1).messages.length, 40);
  assert.equal(states.at(-1).messages[0].text, '10');
});

test('controlled errors preserve successful history and UUID, with explicit loading/error states', async () => {
  const states = []; let calls = 0;
  const request = createChatRequest(async (_, thread) => {
    calls++;
    if (calls === 1) return result;
    assert.equal(thread, uuid);
    throw Object.assign(new ApiError('Зачекайте перед наступним надсиланням.', 429),
      { code: 'rate_limited', committed: false, requiresNewDialogue: false });
  });
  const options = { password: 'synthetic-admin', message: 'Перше', onState: (state) => states.push(state) };
  await request.start(options);
  const history = states.at(-1).messages;
  await request.start({ ...options, message: 'Друге' });
  assert.deepEqual(states.map((state) => state.status), ['loading', 'ready', 'loading', 'error']);
  assert.deepEqual(states.at(-1).messages.slice(0, 2), history);
  assert.equal(states.at(-1).messages[2].text, 'Друге');
  assert.equal(states.at(-1).threadId, uuid);
  assert.equal(states.at(-1).needsNew, false);
  assert.match(states.at(-1).error, /Зачекайте/);
  assert.equal(calls, 2); // No automatic retry after a controlled error.
});

for (const nextPassword of ['', 'synthetic-B']) test(`credential reset clears history/UUID and aborts active work (${nextPassword ? 'change' : 'logout'})`, async () => {
  const late = deferred(); const states = []; const seen = []; let exits = 0;
  const request = createChatRequest(async (...args) => {
    seen.push(args);
    if (seen.length === 1) return result;
    if (seen.length === 2) return late.promise;
    return { answer: 'Нова сесія', thread_id: other };
  });
  const options = { password: 'synthetic-A', message: 'x', onState: (state) => states.push(state), onUnauthorized() { exits++; } };
  await request.start(options);
  const pending = request.start(options);
  assert.equal(seen[1][1], uuid);
  request.reset(options.onState); // Same operation used by the password effect.
  assert.equal(seen[1][3].aborted, true);
  assert.equal(states.at(-1).threadId, null);
  assert.deepEqual(states.at(-1).messages, []);
  const current = request.start({ ...options, password: nextPassword });
  late.reject(Object.assign(new Error('old unauthorized'), { status: 401 }));
  await pending;
  await current;
  assert.equal(exits, 0);
  if (nextPassword) {
    assert.equal(seen[2][1], null);
    assert.equal(seen[2][2], nextPassword);
    assert.equal(states.at(-1).threadId, other);
    assert.deepEqual(states.at(-1).messages.map((item) => item.text), ['x', 'Нова сесія']);
  } else {
    assert.equal(seen.length, 2);
    assert.deepEqual(states.at(-1).messages, []);
  }
});

test('a fresh page controller starts a new dialogue, never reuses the previous page UUID', async () => {
  const threads = [];
  const send = async (_, thread) => { threads.push(thread); return result; };
  const options = { password: 'synthetic-admin', message: 'x', onState() {} };
  const firstPage = createChatRequest(send);
  await firstPage.start(options);
  firstPage.cancel();
  const reloadedPage = createChatRequest(send);
  await reloadedPage.start(options);
  assert.deepEqual(threads, [null, null]);
});

test('panel SSR has safe text, accessible controls, examples and starts no requests', async () => {
  const vite = await createServer({ envDir: false, envFile: false, server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] } });
  try {
    const { default: Panel, ChatMessages } = await vite.ssrLoadModule('/src/AiChatPanel.jsx');
    globalThis.fetch = () => assert.fail('render must not start requests');
    const html = renderToStaticMarkup(React.createElement(Panel));
    for (const label of ['AI-асистент', 'Надіслати', 'Новий діалог', 'Ваше повідомлення', '4000', 'червень 2026', 'найбільші витрати', 'фінансові ризики']) assert.ok(html.includes(label), label);
    assert.match(html, /<textarea[^>]*disabled/);
    assert.match(html, /for="chat-message"/);
    const messages = renderToStaticMarkup(React.createElement(ChatMessages, { messages: [
      { role: 'user', text: '<img src=x onerror=alert(1)>' }, { role: 'assistant', text: '<script>private</script>\nДруга лінія' }] }));
    assert.match(messages, /role="log"/);
    assert.match(messages, /aria-live="polite"/);
    assert.match(messages, /&lt;script&gt;/);
    assert.doesNotMatch(messages, /<script>|<img/);
    assert.match(messages, /\nДруга лінія/);
  } finally { await vite.close(); }
});
