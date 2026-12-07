// Isolated real HTTPS/React/PostgreSQL smoke. No synthetic provider or test routes.
import fs from 'node:fs';
import path from 'node:path';
import { spawn, execFileSync } from 'node:child_process';
import assert from 'node:assert/strict';

const root = path.resolve('..');
const output = path.join(root, '.tools', 'lesson13-smoke');
fs.mkdirSync(output, { recursive: true });
const profile = path.join(output, `edge-${Date.now()}`);
const base = 'https://localhost:8443';
const resume = process.argv.includes('--resume');
const driver = process.argv.includes('--driver');
const fixtures = JSON.parse(fs.readFileSync(path.join(root, driver ? '.tools/lesson13-driver-seed.json' : '.tools/lesson13-smoke-seed.json'), 'utf8').replace(/^\uFEFF/, ''));
const spki = fs.readFileSync(path.join(root, '.tools/lesson13-root-spki.txt'), 'utf8').trim();
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(check, label, timeout = 25000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) { try { if (await check()) return; } catch {} await pause(100); }
  throw new Error(`Timed out: ${label}`);
}
let browser, socket, sequence = 0;
const pending = new Map(), requests = [], evidence = {};
function cdp(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error(`CDP deadline: ${method}`)); }, 15000);
    pending.set(id, { resolve: (v) => { clearTimeout(timer); resolve(v); }, reject: (e) => { clearTimeout(timer); reject(e); } });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const value = await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (value.exceptionDetails) throw new Error('Browser evaluation failed: ' + value.exceptionDetails.text);
  return value.result.value;
}
const fill = (selector, value) => evaluate(`(()=>{const e=document.querySelector(${JSON.stringify(selector)});Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e),'value').set.call(e,${JSON.stringify(value)});e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));})()`);
const click = (label) => evaluate(`Array.from(document.querySelectorAll('button')).find(b=>b.textContent.trim().endsWith(${JSON.stringify(label)})).click()`);
async function screenshot(name) {
  const capture = await cdp('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
  fs.writeFileSync(path.join(output, name + '.png'), Buffer.from(capture.data, 'base64'));
}
async function login() {
  await fill('[name=username]', 'smoke-admin');
  await fill('[name=password]', 'synthetic-admin-password-only');
  await evaluate("document.querySelector('form').requestSubmit()");
  await until(() => evaluate("!!document.querySelector('.app-shell') && document.querySelectorAll('.action-card').length>0"), 'authenticated dashboard');
}
async function api(url, method = 'GET', body) {
  return evaluate(`(async()=>{const session=await(await fetch('/api/auth/session')).json();const r=await fetch(${JSON.stringify(url)},{method:${JSON.stringify(method)},headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},${body ? 'body:'+JSON.stringify(JSON.stringify(body))+',' : ''}});return {status:r.status,body:r.status===204?null:await r.json()};})()`);
}
const card = (label) => `[data-action-id="${fixtures.actions[label]}"]`;
async function decide(label, index, status) {
  await evaluate(`document.querySelector(${JSON.stringify(card(label))}).querySelectorAll('button')[${index}].click()`);
  await until(() => evaluate(`document.querySelector(${JSON.stringify(card(label))}).classList.contains('action-${status}')`), label + ' decision');
}
try {
  browser = spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', [
    '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync', '--disable-component-update',
    '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=127.0.0.1;localhost',
    `--ignore-certificate-errors-spki-list=${spki}`, '--remote-debugging-address=127.0.0.1',
    '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'],
    { stdio: 'ignore', windowsHide: true });
  await until(() => fs.existsSync(path.join(profile, 'DevToolsActivePort')), 'Edge start');
  const port = fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0];
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(p => p.type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.addEventListener('open', resolve, { once: true }); socket.addEventListener('error', reject, { once: true }); });
  socket.addEventListener('message', event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const handler = pending.get(message.id);
      if (handler) { pending.delete(message.id); message.error ? handler.reject(new Error(message.error.message)) : handler.resolve(message.result); }
    }
    if (message.method === 'Fetch.requestPaused') {
      const { requestId, request } = message.params;
      const allowed = request.url.startsWith(base + '/');
      requests.push({ url: request.url, allowed });
      void cdp(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest', allowed ? { requestId } : { requestId, errorReason: 'BlockedByClient' }).catch(() => {});
    }
  });
  await cdp('Page.enable'); await cdp('Runtime.enable');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await cdp('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] });
  const navigation = await cdp('Page.navigate', { url: base });
  if (navigation.errorText) throw new Error('HTTPS navigation: ' + navigation.errorText);
  await until(() => evaluate("!!document.querySelector('[name=username]')"), 'HTTPS login page');
  assert.equal(requests.some(r => r.url.includes('/api/summary') || r.url.includes('/api/transactions')), false);
  await screenshot('01-login');
  await fill('[name=username]', 'wrong'); await fill('[name=password]', 'wrong');
  await evaluate("document.querySelector('form').requestSubmit()");
  await until(() => evaluate("!!document.querySelector('[role=alert]')"), 'wrong credentials');
  await login();
  const cookies = (await cdp('Network.getCookies', { urls: [base] })).cookies;
  const sessionCookie = cookies.find(c => c.name === '__Host-admin');
  assert(sessionCookie && sessionCookie.secure && sessionCookie.httpOnly && sessionCookie.sameSite === 'Strict' && sessionCookie.path === '/');
  evidence.cookie = { secure: sessionCookie.secure, httpOnly: sessionCookie.httpOnly, sameSite: sessionCookie.sameSite, path: sessionCookie.path };
  assert.equal(await evaluate("document.cookie.includes('__Host-admin')"), false);
  if (!driver) assert.equal((await api('/api/summary')).body.balance, resume ? '924.60' : '900.00');
  assert(!JSON.stringify((await api('/api/transactions')).body).includes('FOREIGN_OWNER_PRIVATE'));
  assert.equal((await api('/api/ai/actions/' + fixtures.foreign_action)).status, 404);
  await screenshot('02-dashboard');
  if (!resume) {
  await fill('#transaction-type', 'income'); await fill('#transaction-amount', '250.00');
  await fill('#transaction-category', 'Smoke browser'); await fill('#transaction-description', 'Smoke browser transaction');
  await evaluate("document.querySelector('.transaction-form').requestSubmit()");
  await until(async () => (await api('/api/summary')).body.balance === '1150.00', 'create and balance');
  await until(() => evaluate("document.querySelector('tbody').textContent.includes('Smoke browser transaction')"), 'React transaction');
  await screenshot('03-created-balance');
  const created = (await api('/api/transactions')).body.find(row => row.description === 'Smoke browser transaction');
  assert(created);
  assert.equal((await api('/api/transactions/' + created.id, 'DELETE')).status, 204);
  await click('Оновити дані');
  await until(async () => (await api('/api/summary')).body.balance === '900.00', 'delete and balance');
  await screenshot('04-pending-actions');
  await decide('confirm', 0, 'confirmed');
  const repeated = await api(`/api/ai/actions/${fixtures.actions.confirm}/confirm`, 'POST');
  assert.equal(repeated.status, 200);
  await decide('cancel', 1, 'cancelled');
  await decide('stale', 0, 'failed');
  assert.match(await evaluate(`document.querySelector(${JSON.stringify(card('stale'))}).textContent`), /змінилася/);
  await decide('category', 0, 'confirmed');
  await evaluate(`window.originalFetch=window.fetch;window.dropOnce=true;window.fetch=async(...args)=>{const response=await window.originalFetch(...args);if(window.dropOnce&&args[1]?.method==='POST'&&String(args[0]).includes(${JSON.stringify(fixtures.actions.recovery)})&&String(args[0]).endsWith('/confirm')){window.dropOnce=false;throw new TypeError('synthetic dropped response');}return response;}`);
  await decide('recovery', 0, 'confirmed');
  await screenshot('05-decisions-recovered');
  assert.equal((await api('/api/ai/chat', 'POST', { message: 'Smoke AI disabled' })).status, 503);
  }
  assert.match(await evaluate('document.body.textContent'), /AI тимчасово вимкнений/);
  if (driver) {
    await decide('confirm', 0, 'confirmed');
    assert.equal((await api(`/api/ai/actions/${fixtures.actions.confirm}/confirm`, 'POST')).status, 200);
    await decide('cancel', 1, 'cancelled');
    await evaluate(`window.originalFetch=window.fetch;window.dropOnce=true;window.fetch=async(...args)=>{const r=await window.originalFetch(...args);if(window.dropOnce&&args[1]?.method==='POST'&&String(args[0]).includes(${JSON.stringify(fixtures.actions.recovery)})&&String(args[0]).endsWith('/confirm')){window.dropOnce=false;throw new TypeError('synthetic dropped response');}return r;}`);
    await decide('recovery', 0, 'confirmed');
    await screenshot('08-psycopg-actions');
  }
  const restartStart = Date.now();
  execFileSync('docker', ['compose', '--env-file', 'smoke/empty.env', '-f', 'compose.render-smoke.yaml', 'restart', 'web'], { cwd: root, stdio: 'ignore', windowsHide: true });
  await until(async () => (await fetch(base + '/health')).ok, 'web restart ready');
  evidence.restartCommandToReadySeconds = (Date.now() - restartStart) / 1000;
  assert.equal((await api('/api/summary')).status, 401);
  await click('Оновити дані');
  await until(() => evaluate("!!document.querySelector('[name=username]') && !document.querySelector('.app-shell')"), 'restart revokes session');
  await login();
  await until(() => evaluate(`!!document.querySelector(${JSON.stringify(card('restart'))})`), 'persistent pending recovery');
  await decide('restart', 1, 'cancelled');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  assert.equal(await evaluate('document.documentElement.scrollWidth<=innerWidth'), true);
  await screenshot('06-mobile-dashboard');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  const retained = (await cdp('Network.getCookies', { urls: [base] })).cookies.find(c => c.name === '__Host-admin').value;
  await click('Вийти');
  await until(() => evaluate("!!document.querySelector('[name=username]') && !document.querySelector('.app-shell') && !document.querySelector('.action-card')"), 'logout private UI cleared');
  await screenshot('07-logout');
  await cdp('Network.setCookie', { name: '__Host-admin', value: retained, url: base, secure: true, httpOnly: true, sameSite: 'Strict', path: '/' });
  assert.equal((await api('/api/summary')).status, 401);
  const storage = await evaluate("JSON.stringify({local:{...localStorage},session:{...sessionStorage}})");
  assert(!storage.includes('synthetic-admin-password-only') && !storage.includes('__Host-admin') && !storage.includes(retained));
  assert(!requests.some(r => /generativelanguage|telegram|neon\./.test(r.url)));
  assert(!requests.some(r => r.url.includes('synthetic-admin-password-only') || r.url.includes(retained)));
  evidence.checks = ['login','wrong-credentials','private-before-login','cookie-flags','create','delete','owner-scope','confirm','cancel','repeat-confirm','version','lost-response-recovery','AI-disabled','restart-persistence','restart-login','logout-revocation','storage','mobile'];
  evidence.requests = requests.length;
  fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2));
  console.log('RENDER_BROWSER_OK', evidence.checks.length, 'checks; screenshots:', output);
} catch (error) {
  if (socket?.readyState === WebSocket.OPEN) {
    try { await screenshot('debug-failure'); console.log('BROWSER_DEBUG', await evaluate('JSON.stringify({url:location.href,text:document.body.innerText.slice(0,500)})')); } catch {}
  }
  throw error;
} finally {
  if (socket?.readyState === WebSocket.OPEN) { try { await cdp('Browser.close'); } catch {} socket.close(); }
  if (browser && browser.exitCode === null) browser.kill();
}
