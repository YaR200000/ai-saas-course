// Actual React effects/DOM -> Vite proxy -> FastAPI -> guarded PostgreSQL.
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import { proxyOptions } from '../local-proxy.js';

const [backend, profile, executable] = process.argv.slice(2);
assert.match(backend, /^http:\/\/127\.0\.0\.1:\d+$/);
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(check, label, timeout = 15000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) { try { if (await check()) return; } catch {} await pause(60); }
  throw new Error(`Timed out: ${label}`);
}
const vite = await createServer({ logLevel: 'error', optimizeDeps: { noDiscovery: true, include: ['react-dom/client'] },
  server: { port: 0, strictPort: false, hmr: false, proxy: proxyOptions(backend) } });
let browser, socket;
const pending = new Map(); let sequence = 0;
async function screenshot(name) {
  const directory = path.join(path.dirname(profile), 'screenshots');
  fs.mkdirSync(directory, { recursive: true });
  const capture = await cdp('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
  const filename = path.join(directory, `${name}.png`);
  fs.writeFileSync(filename, Buffer.from(capture.data, 'base64'));
  console.log('BROWSER_SCREENSHOT', filename);
}
function cdp(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error(`CDP deadline: ${method}`)); }, 10000);
    pending.set(id, { resolve: (v) => { clearTimeout(timer); resolve(v); }, reject: (e) => { clearTimeout(timer); reject(e); } });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const result = await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (result.exceptionDetails) throw new Error('Browser evaluation failed');
  return result.result.value;
}
const click = (label) => evaluate(`Array.from(document.querySelectorAll('button')).find(b=>b.textContent.trim()===${JSON.stringify(label)}).click()`);
const fill = (selector, value) => evaluate(`(()=>{const e=document.querySelector(${JSON.stringify(selector)});Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e),'value').set.call(e,${JSON.stringify(value)});e.dispatchEvent(new Event('input',{bubbles:true}));})()`);
async function login() { await fill('#admin-password', 'synthetic-admin'); await evaluate("document.querySelector('.admin-access').requestSubmit()"); await until(() => evaluate("!!document.querySelector('.actions-panel') && !document.querySelector('#chat-message').disabled"), 'login'); }
async function send(text, count) {
  await fill('#chat-message', text); await evaluate("document.querySelector('.chat-form').requestSubmit()");
  await until(() => evaluate(`document.querySelectorAll('.action-card').length===${count} && document.querySelector('.chat-form').getAttribute('aria-busy')==='false'`), 'proposal');
}
async function decision(index, label) { await evaluate(`Array.from(document.querySelectorAll('.action-card'))[${index}].querySelectorAll('button')[${label === 'confirm' ? 0 : 1}].click()`); }
try {
  await vite.listen();
  const base = `http://127.0.0.1:${vite.httpServer.address().port}`;
  browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync', '--disable-component-update',
    '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=127.0.0.1;localhost',
    '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'],
    { stdio: 'ignore', windowsHide: true });
  const portFile = path.join(profile, 'DevToolsActivePort');
  await until(() => fs.existsSync(portFile), 'Edge start');
  const port = fs.readFileSync(portFile, 'utf8').split('\n')[0];
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find((page) => page.type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.addEventListener('open', resolve, { once: true }); socket.addEventListener('error', reject, { once: true }); });
  socket.addEventListener('message', (event) => {
    const message = JSON.parse(event.data);
    if (message.id) { const waiter = pending.get(message.id); if (waiter) { pending.delete(message.id); message.error ? waiter.reject(new Error(message.error.message)) : waiter.resolve(message.result); } }
    if (message.method === 'Fetch.requestPaused') {
      const { requestId, request } = message.params;
      const allowed = request.url.startsWith(base + '/');
      void cdp(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest', allowed ? { requestId } : { requestId, errorReason: 'BlockedByClient' }).catch(() => {});
    }
  });
  await cdp('Page.enable'); await cdp('Runtime.enable'); await cdp('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] });
  await cdp('Page.navigate', { url: base });
  await until(() => evaluate("!!document.querySelector('#chat-heading')"), 'React mount');
  await login();
  await screenshot('01-dashboard-chat');
  await send('CREATE synthetic income', 1);
  await screenshot('02-pending-create');
  assert.match(await evaluate("document.querySelector('.action-card').textContent"), /12,30/);
  await evaluate("document.querySelector('.action-card button').click();document.querySelector('.action-card button').click()");
  await until(() => evaluate("document.querySelectorAll('.action-confirmed').length===1 && document.querySelectorAll('tbody tr').length===1"), 'confirm + dashboard refresh');
  await screenshot('04-confirmed');
  await evaluate("document.querySelector('.transaction-reference summary').click()");
  assert.equal(await evaluate("document.querySelector('.transaction-reference input').value"), '1');
  await send('CATEGORY transaction_id 1', 2); await screenshot('03-pending-category'); await decision(1, 'confirm');
  await until(() => evaluate("document.querySelectorAll('.action-confirmed').length===2 && document.querySelector('tbody').textContent.includes('Нова категорія')"), 'category refresh');
  await send('CREATE cancellation', 3); await decision(2, 'cancel');
  await until(() => evaluate("document.querySelectorAll('.action-cancelled').length===1"), 'cancel');
  await screenshot('05-cancelled');
  await send('CREATE dropped response', 4);
  await evaluate(`window.originalFetch=window.fetch;window.dropOnce=true;window.failSummary=true;window.fetch=async(...args)=>{
    const url=String(args[0]);if(window.failSummary && url==='/api/summary')return new Response('{}',{status:503});
    const response=await window.originalFetch(...args);
    if(window.dropOnce && args[1]?.method==='POST' && url.endsWith('/confirm')){window.dropOnce=false;throw new TypeError('synthetic lost response');}return response;}`);
  await decision(3, 'confirm');
  await until(() => evaluate("document.querySelectorAll('.action-confirmed').length===3 && document.querySelector('.actions-panel').textContent.includes('dashboard не вдалося оновити')"), 'recovery and failed refresh');
  await evaluate('window.failSummary=false'); await click('Оновити dashboard');
  await until(() => evaluate("document.querySelectorAll('tbody tr').length===2 && !document.querySelector('.actions-panel').textContent.includes('dashboard не вдалося оновити')"), 'manual dashboard recovery');
  await send('CREATE reload pending', 5);
  const pendingId = await evaluate("document.querySelectorAll('.action-card')[4].dataset.actionId");
  await cdp('Page.reload', { ignoreCache: true });
  await until(() => evaluate("!!document.querySelector('#admin-password')"), 'reload'); await login();
  await until(() => evaluate("document.querySelectorAll('.action-card').length===1"), 'pending recovery');
  assert.equal(await evaluate("document.querySelector('.action-card').dataset.actionId"), pendingId);
  await evaluate('window.clockBefore=Date.now;Date.now=()=>window.clockBefore()+1800001');
  await until(() => evaluate("document.querySelector('.action-card').textContent.includes('прострочена') && document.querySelector('.action-card button').disabled"), 'expiry');
  await evaluate('Date.now=window.clockBefore');
  await until(() => evaluate("!document.querySelector('.action-card button').disabled"), 'clock restore');
  await decision(0, 'cancel'); await until(() => evaluate("document.querySelectorAll('.action-cancelled').length===1"), 'cancel restored action');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  assert.equal(await evaluate('document.documentElement.scrollWidth<=innerWidth'), true);
  await screenshot('06-mobile');
  await click('Завершити адміністративний режим');
  await until(() => evaluate("!document.querySelector('.action-card') && document.querySelector('#chat-message').disabled"), 'logout');
  console.log('ACTIONS_BROWSER_OK create,category,cancel,double-click,recovery,refresh-failure,reload,expiry,mobile,logout');
} finally {
  if (socket?.readyState === WebSocket.OPEN) { try { await cdp('Browser.close'); } catch {} socket.close(); }
  if (browser && browser.exitCode === null) browser.kill();
  await vite.close();
}
