import React, { useEffect, useRef, useState } from 'react';
import AiActionCard from './AiActionCard.jsx';
import { createActionRequest, emptyActions } from './aiActionRequest.js';

export default function AiActionsPanel({ password, pending, isCurrent, onUnauthorized, onConfirmed, actions = [], recoveryVersion = 0, runAdmin, refreshFailed, onRefresh }) {
  const [state, setState] = useState(emptyActions);
  const [now, setNow] = useState(Date.now);
  const controller = useRef(null);
  if (!controller.current) controller.current = createActionRequest();
  const latest = useRef(null);
  latest.current = { password, pending, isCurrent, onUnauthorized, onConfirmed, onState: setState };
  useEffect(() => {
    controller.current.cancel(); setState(emptyActions());
    if (password) void controller.current.load(latest.current);
    return () => controller.current.cancel();
  }, [password]);
  useEffect(() => { if (password) controller.current.accept(actions, latest.current); }, [actions, password]);
  useEffect(() => { if (password && recoveryVersion) void controller.current.load(latest.current); }, [recoveryVersion]);
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, []);
  if (!password) return null;
  const decision = (action, operation) => {
    // Controller admission happens immediately; shared gate blocks other mutations.
    void runAdmin(() => controller.current.run(action, operation, latest.current));
  };
  return <section className="actions-panel" aria-labelledby="actions-heading">
    <div className="chat-heading"><h3 id="actions-heading">Запропоновані дії</h3>
      <button type="button" className="button secondary" disabled={pending || state.loading || Boolean(state.busyId)}
        onClick={() => void controller.current.load(latest.current)}>Відновити пропозиції</button></div>
    <p>AI лише пропонує. Фінансові зміни виконує сервер після натискання «Підтвердити».</p>
    {state.loading && <p role="status">Відновлюємо серверний стан…</p>}
    {state.error && <p className="notice-error" role="alert">{state.error}</p>}
    {!state.loading && !state.actions.length && <p>Немає завантажених пропозицій.</p>}
    {state.actions.map((action) => <AiActionCard key={action.action_id} action={action} now={now}
      busy={state.busyId === action.action_id} blocked={pending || state.loading || Boolean(state.busyId && state.busyId !== action.action_id)}
      unknown={state.unknown.includes(action.action_id)} onDecision={decision} />)}
    {state.unknown.filter((id) => !state.actions.some((action) => action.action_id === id)).map((id) =>
      <p key={id}>Невідомий результат дії <code>{id}</code>. <button className="button secondary" type="button"
        disabled={pending || state.loading || Boolean(state.busyId)} onClick={() => decision({ action_id: id }, 'recover')}>Перевірити стан</button></p>)}
    {refreshFailed && state.actions.some((action) => action.status === 'confirmed') && <div role="alert">
      <p>Дію підтверджено, але dashboard не вдалося оновити. Повторювати фінансову дію не потрібно.</p>
      <button type="button" className="button secondary" disabled={pending} onClick={onRefresh}>Оновити dashboard</button>
    </div>}
  </section>;
}
