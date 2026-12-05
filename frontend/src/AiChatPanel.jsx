import React, { useEffect, useRef, useState } from 'react';
import { createChatRequest, emptyChat } from './aiChatRequest.js';
import AiActionsPanel from './AiActionsPanel.jsx';

const examples = ['Покажи мої витрати за червень 2026 року.',
  'Які найбільші витрати за цей період?', 'Які фінансові ризики ти бачиш?'];

export function ChatMessages({ messages }) {
  return <ol className="chat-messages" role="log" aria-label="Історія діалогу" aria-live="polite" aria-relevant="additions">
    {messages.map((message, index) => <li key={index} className={`chat-message chat-${message.role}`}>
      <strong>{message.role === 'user' ? 'Ви' : 'AI-асистент'}</strong><p>{message.text}</p>
    </li>)}
  </ol>;
}

export default function AiChatPanel({ password = '', pending = false, onUnauthorized, isCurrent,
  onConfirmed, runAdmin = (operation) => operation(), refreshFailed = false, onRefresh }) {
  const [state, setState] = useState(emptyChat);
  const [input, setInput] = useState('');
  const [actions, setActions] = useState([]);
  const [recoveryVersion, setRecoveryVersion] = useState(0);
  const request = useRef(null);
  const field = useRef(null);
  if (!request.current) request.current = createChatRequest();
  useEffect(() => {
    request.current.reset(setState);
    setInput('');
    return () => request.current.cancel();
  }, [password]);
  const loading = state.status === 'loading';
  const length = [...input].length;
  const submit = (event) => {
    event.preventDefault();
    if (loading || pending || state.needsNew || !password || !input.trim() || length > 4000) return;
    void request.current.start({ message: input, password, pending, onState: setState, onUnauthorized, isCurrent,
      onActions: setActions, onRecover: () => setRecoveryVersion((n) => n + 1) });
    setInput('');
  };
  const reset = () => {
    request.current.reset(setState);
    setInput('');
    field.current?.focus();
  };
  return <section className="panel ai-panel chat-panel" aria-labelledby="chat-heading">
    <div className="chat-heading"><h2 id="chat-heading">AI-асистент</h2>
      <button type="button" className="button secondary" onClick={reset}>Новий діалог</button></div>
    <p id="chat-hint">Запитуйте про фінанси або попросіть підготувати дію. Асистент не змінює операції без окремого підтвердження кнопкою.</p>
    {!password && <p>Для спілкування введіть адміністративний пароль вище.</p>}
    {!state.messages.length && <div className="chat-empty"><p>Почніть із фінансового запитання:</p>
      <ul>{examples.map((example) => <li key={example}><button type="button" className="chat-example"
        disabled={!password || pending} onClick={() => { setInput(example); field.current?.focus(); }}>{example}</button></li>)}</ul></div>}
    {password && state.messages.length > 0 && <ChatMessages messages={state.messages} />}
    {loading && <p role="status"><span className="ai-spinner" aria-hidden="true" /> Очікуємо відповідь AI-асистента…</p>}
    {state.error && <p className="notice-error" role="alert">{state.error}</p>}
    {state.needsNew && <p>Щоб продовжити без повтору попереднього запиту, натисніть «Новий діалог».</p>}
    <form className="chat-form" onSubmit={submit} aria-busy={loading}>
      <div className="form-field"><label htmlFor="chat-message">Ваше повідомлення</label>
        <textarea id="chat-message" ref={field} value={input} rows={3} maxLength={8000}
          disabled={!password || loading || pending || state.needsNew} aria-describedby="chat-hint chat-count"
          onChange={(event) => setInput([...event.target.value].slice(0, 4000).join(''))} />
        <small id="chat-count">{length} / 4000 символів</small></div>
      <button type="submit" className="button primary" disabled={!password || loading || pending || state.needsNew || !input.trim() || length > 4000}>Надіслати</button>
    </form>
    <AiActionsPanel password={password} pending={pending} isCurrent={isCurrent} onUnauthorized={onUnauthorized}
      actions={actions} recoveryVersion={recoveryVersion} onConfirmed={onConfirmed} runAdmin={runAdmin}
      refreshFailed={refreshFailed} onRefresh={onRefresh} />
    <p className="ai-footnote">Відповіді AI можуть бути неточними. Перевіряйте їх за записами. Історія зберігається лише в пам’яті цієї сторінки; автоматичних повторів немає.</p>
  </section>;
}
