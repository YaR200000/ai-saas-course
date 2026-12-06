import test from 'node:test';
import assert from 'node:assert/strict';
import { apiFetch, configureSession, authRequest } from '../src/session.js';

test('production uses cookies and CSRF, strips legacy Bearer, clears expired session', async () => {
  const original = globalThis.fetch;
  let expired = 0;
  try {
    configureSession({ mode: 'production', csrf: 'synthetic-csrf' }, () => expired++);
    globalThis.fetch = async (path, options) => {
      assert.equal(options.credentials, 'same-origin');
      assert.equal(options.headers.has('authorization'), false);
      assert.equal(options.headers.get('x-csrf-token'), 'synthetic-csrf');
      return new Response('{}', { status: 401 });
    };
    assert.equal((await apiFetch('/api/transactions', { method: 'POST', headers: { Authorization: 'Bearer forbidden' } })).status, 401);
    assert.equal(expired, 1);
  } finally { globalThis.fetch = original; configureSession({ mode: 'local' }, () => {}); }
});

test('logout generation rejects old responses', async () => {
  const original = globalThis.fetch;
  try {
    configureSession({ mode: 'production', csrf: 'old' }, () => {});
    let finish;
    globalThis.fetch = () => new Promise((resolve) => { finish = resolve; });
    const pending = apiFetch('/api/summary');
    configureSession({ mode: 'production', csrf: null }, () => {});
    finish(new Response('{}'));
    await assert.rejects(pending, { name: 'AbortError' });
  } finally { globalThis.fetch = original; configureSession({ mode: 'local' }, () => {}); }
});

test('login sends only same-origin credentials with custom CSRF header', async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async (path, options) => {
      assert.equal(path, '/api/auth/login');
      assert.equal(options.credentials, 'same-origin');
      assert.equal(options.headers['X-CSRF-Token'], 'login');
      return new Response('{}', { status: 429 });
    };
    await assert.rejects(authRequest('login', { method: 'POST' }), /п’ять хвилин/);
  } finally { globalThis.fetch = original; }
});
