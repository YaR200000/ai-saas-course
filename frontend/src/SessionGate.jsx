import React, { useEffect, useState } from 'react';
import App from './App.jsx';
import { authRequest, configureSession } from './session.js';

export default function SessionGate() {
  const [session, setSession] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const apply = (value) => {
    configureSession(value, () => apply({ mode: 'production', authenticated: false, csrf: null }));
    setSession(value); setEpoch((n) => n + 1);
  };
  useEffect(() => {
    let active = true;
    // Mode must come from an explicit server response, never an error fallback.
    fetch('/api/auth/session', { credentials: 'same-origin', cache: 'no-store', redirect: 'error' })
      .then(async (response) => {
        if (!active) return;
        if (!response.ok) throw new Error();
        const value = await response.json();
        if (value.mode === 'local') { if (active) apply(value); return; }
        if (value.mode !== 'production' || typeof value.authenticated !== 'boolean') throw new Error();
        if (active) apply(value);
      }).catch(() => { if (active) setError('Не вдалося перевірити сесію. Оновіть сторінку.'); });
    return () => { active = false; };
  }, []);
  if (!session) return <main><p role="status">{error || 'Перевіряємо сесію…'}</p></main>;
  if (session.mode === 'local') return <App />;
  const logout = async () => {
    setBusy(true); setError('');
    // Clear private UI and invalidate outstanding responses immediately.
    apply({ mode: 'production', authenticated: false, csrf: session.csrf });
    try { await authRequest('logout', { method: 'POST' }); apply({ mode: 'production', authenticated: false, csrf: null }); }
    catch (e) { setError(`${e.message} Вихід на сервері не підтверджено; повторіть його.`); }
    finally { setBusy(false); }
  };
  if (session.authenticated) return <><button className="button secondary" onClick={logout}>Вийти</button>
    <App key={epoch} production /></>;
  return <main><h1>Вхід адміністратора</h1><form onSubmit={async (event) => {
    event.preventDefault(); const form = event.currentTarget;
    const data = new FormData(form); form.reset(); setBusy(true); setError('');
    try { const value = await authRequest('login', { method: 'POST', body: JSON.stringify({ username: data.get('username'), password: data.get('password') }) });
      apply({ ...value, mode: 'production' }); }
    catch (e) { setError(e.message); } finally { setBusy(false); }
  }}><label>Ім’я <input name="username" autoComplete="username" required maxLength={128} /></label>
    <label>Пароль <input name="password" type="password" autoComplete="current-password" required maxLength={1024} /></label>
    <button disabled={busy}>Увійти</button></form>{error && <p role="alert">{error}</p>}
    {session.csrf && <button disabled={busy} onClick={logout}>Повторити вихід</button>}</main>;
}
