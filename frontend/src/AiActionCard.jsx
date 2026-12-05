import React from 'react';
import { actionErrorMessage, formatCalendarDate, formatDate, formatMoney } from './api.js';
import { expiredAction } from './aiActionRequest.js';

const labels = { pending: 'Очікує підтвердження', confirmed: 'Підтверджено', cancelled: 'Скасовано', failed: 'Не виконано' };
export default function AiActionCard({ action, busy = false, blocked = false, unknown = false, now = Date.now(), onDecision }) {
  const expired = action.status === 'pending' && expiredAction(action, now);
  const create = action.action_type === 'create_transaction';
  const data = create ? action.payload : action.before;
  const disabled = busy || blocked || unknown || expired || action.status !== 'pending';
  return <article className={`action-card action-${action.status}`} aria-busy={busy} data-action-id={action.action_id}>
    <h3>{create ? 'Додати фінансову операцію' : 'Змінити категорію операції'}</h3>
    <p className="action-status" role="status">{expired ? 'Пропозиція прострочена' : labels[action.status]}</p>
    {!create && <p>Операція ID: <code>{action.payload.transaction_id}</code></p>}
    <dl className="action-details">
      <dt>Тип</dt><dd>{data.type === 'income' ? 'Дохід' : 'Витрата'}</dd>
      <dt>Сума</dt><dd>{formatMoney(data.amount)}</dd>
      <dt>Дата</dt><dd>{formatCalendarDate(data.date)}</dd>
      <dt>{create ? 'Категорія' : action.status === 'confirmed' ? 'Категорія до зміни' : 'Поточна категорія'}</dt><dd>{data.category}</dd>
      {!create && <><dt>Запропонована категорія</dt><dd>{action.payload.category}</dd></>}
      <dt>Опис</dt><dd>{data.description}{data.description_truncated && '…'}</dd>
    </dl>
    <p>Створено: {formatDate(action.created_at)} · Діє до: <time dateTime={action.expires_at}>
      {new Intl.DateTimeFormat('uk-UA', { dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Kyiv' }).format(new Date(action.expires_at))}</time></p>
    {action.error_code && <p className="notice-error">{actionErrorMessage(action.error_code)}</p>}
    {action.status === 'confirmed' && <p>Збережено операцію ID: <code>{action.result.id}</code>. Фінансові дані підтверджено сервером.</p>}
    {unknown && <p role="alert">Результат невідомий. Спочатку перевірте серверний стан.</p>}
    <div className="action-buttons">
      <button type="button" className="button primary" disabled={disabled} onClick={() => onDecision(action, 'confirm')}>Підтвердити</button>
      <button type="button" className="button secondary" disabled={disabled} onClick={() => onDecision(action, 'cancel')}>Скасувати</button>
      {unknown && <button type="button" className="button secondary" disabled={busy || blocked} onClick={() => onDecision(action, 'recover')}>Перевірити стан</button>}
    </div>
    {busy && <p role="status">Перевіряємо та зберігаємо рішення…</p>}
  </article>;
}
