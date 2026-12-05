# Урок 12: зміна контракту

Backend додає обов'язкове поле `actions` до успішної відповіді Chat та окремі
owner-scoped Actions API. React validator оновлено до трьох полів.
Точний новий контракт і recovery: [AI_ACTIONS_NOTES.md](../AI_ACTIONS_NOTES.md).
Нижче збережено попередній опис уроку 11.

# AI Chat HTTP API (локальний навчальний Backend)

`POST /api/ai/chat`, `Content-Type: application/json`,
`Authorization: Bearer <ADMIN_PASSWORD>`. Потрібні loopback client, Host
localhost/127.0.0.1 та чинні local-origin guards. Не призначено для публічного
розгортання. Owner визначає лише серверний `API_ALLOWED_USER_ID`.

Новий діалог:
```json
{"message":"Покажи витрати за червень 2026 року"}
```
Відповідь 200:
```json
{"answer":"За записами витрати становлять 123.45 UAH.","thread_id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}
```
Продовження:
```json
{"message":"А найбільші витрати?","thread_id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}
```

message — строгий непорожній рядок до 4000 символів (whitespace-only заборонено).
thread_id — UUID, необов'язковий; null також означає новий діалог. Додаткові поля
заборонено, зокрема owner_id, prompt, model і tools. JSON body до 32768 байтів
незалежно від Content-Length; читання обмежено 5 секундами. Перевірка Bearer
передує читанню body та доступу до Memory. Кожна відповідь має no-store.

Помилка:
```json
{"detail":{"code":"thread_not_found","committed":false}}
```

| HTTP | code | Значення |
|---|---|---|
| 401 | unauthorized | Відсутній/неправильний Bearer, WWW-Authenticate: Bearer |
| 403 | forbidden | Local access guards відхилили запит |
| 404 | thread_not_found | Однаково для чужого, невідомого та простроченого UUID |
| 408 | request_timeout | Читання body не завершилось за 5 с |
| 409 | chat_busy, thread_busy | Уже активний workflow або maintenance |
| 413 | request_too_large, context_limit | Завеликий body або контекст |
| 422 | invalid_request, invalid_message | Некоректні JSON, UUID, поля або message |
| 429 | rate_limited | 10 допущених повідомлень за rolling 60 с |
| 429 | provider_limited | Локальний provider budget або Gemini 429 |
| 429 | thread_quota | Квота діалогів |
| 502 | invalid_model, answer_limit, model_budget, tool_budget | Непридатна відповідь/перевищений workflow budget |
| 503 | authorization_unavailable | ADMIN_PASSWORD не налаштовано |
| 503 | chat_unavailable, model_unavailable | Немає конфігурації або сервіс недоступний |
| 503 | service_closing, closed | Shutdown, нові workflow заборонено |
| 503 | cleanup_failed | Не завершено видалення checkpoint-thread |
| 504 | timeout | Deadline або timeout провайдера/Tools |

Інші фіксовані внутрішні коди Memory/Tools (`memory_unavailable`,
`workflow_unavailable`, `incomplete_workflow`, `invalid_tool_result`,
`tool_result_limit`, `invalid_tool_data`, `tool_unavailable`, `invalid_owner`)
повертають 503 без сирих винятків або provider payload.
Retry-After є лише коли відомий час допуску: rolling window або локальний
добовий provider budget. Для upstream 429, concurrency і thread quota час
невідомий, тому заголовок не вигадується. Автоматичних retries немає.

`committed:true` при cleanup_failed означає, що успішний turn уже опубліковано:
не слід автоматично повторювати повідомлення. Якщо це перший turn і UUID не
отримано через помилку/втрату відповіді, відновлення діалогу через HTTP поки
недоступне. Навіть cancellation після commit не скасовує опублікований стан.
Новий frontend має зберігати UUID після 200, явно обробляти 404 і не повторювати
невизначені результати автоматично. Відповіді моделі відображати як недовірений
текст, не як raw HTML.

## Lifecycle та обмеження

Один ChatRuntime/Memory/скомпільований StateGraph/InMemorySaver/SDK adapter на
процес та event loop створюється у FastAPI lifespan, після перевірки схеми БД.
Міграції не запускаються. Використовуються чинні GEMINI_API_KEY, GEMINI_MODEL,
GEMINI_TIMEOUT_SECONDS; нових env variables немає. Без ключа/коректних settings
CRUD працює, Chat повертає 503. Tracing policy застосовується bootstrap до
імпортів SDK/Graph; це не заміна мережевим обмеженням.

TTL maintenance кожні 60 с видаляє неактивні діалоги (і порожні також).
Busy пропускається до наступного циклу; lookup уже відхиляє expired UUID.
Гарантії Memory збережені: TTL 1800 с, 5 діалогів/owner, 50 загалом,
20 завершених turn, контекст 128 KiB, 3 model calls, 3 tool calls,
90-секундний кооперативний deadline, bounded checkpoint rotation.

При shutdown закривається admission, скасовується maintenance, Memory скасовує
compute та чекає shielded cleanup, потім завершуються активні Chat/Analysis
HTTP tasks, закриваються Chat SDK, Analysis SDK і DB engine. Lifespan shield
не дозволяє звичайному cancellation закрити engine перед worker. Якщо cleanup
не вдався, повідомлення журналу фіксоване, ресурси закриваються після worker.
Жорстке завершення процесу ОС і блокуючі синхронні драйвери не мають такої
гарантії. InMemorySaver не забезпечує persistence після restart.

Chat: 10 допущених turn/хв, фактичні спроби SDK — 6/rolling хв і 60/київську
добу. Одна turn може витратити до 3 спроб; помилки не повертають бюджет.
Заблоковані до SDK спроби не збільшують provider counter. Допущені HTTP turn
рахуються також при busy/невідомому thread, що обмежує повторні запити.
Ліміти глобальні для локального процесу, без необмежених owner/IP кешів.

AI Analysis не послаблено: власні 60-секундний інтервал, один active workflow,
GEMINI_DAILY_LIMIT (типово 20). Спільного provider limiter немає: можливі
одночасно один Analysis та один Chat виклик. Верхня межа за конфігурацією —
60 + GEMINI_DAILY_LIMIT спроб/київську добу (типово 80), у rolling хвилину
до 6 Chat + 1 Analysis. Це не гарантія відповідності тарифним квотам Gemini.
Ліміти не спільні між процесами, скидаються після restart. Використовувати
один worker; для production потрібні shared admission та durable storage.

## Перевірки

tests/test_chat_api.py використовує ASGITransport, справжній lifespan,
StateGraph, Memory, financial executor та SQLite; SDK працює через
httpx.MockTransport. Мережевий guard відхиляє ненавмисні зовнішні звернення.
SQLite не підтверджує PostgreSQL READ ONLY / statement_timeout: ці гарантії
залишаються предметом погоджених окремих PostgreSQL-тестів.
