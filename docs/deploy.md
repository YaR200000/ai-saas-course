# Урок 13: Finspace на Render

Стан на **07.12.2026**: **Your service is live**. Розгорнутий application commit:
`2f2ad74aabd19408e84135885c5b5da44b0abf58`, гілка `deploy/render`.
Публічна адреса: https://ai-saas-course-30y5.onrender.com.
Хмарні результати підтверджені користувачем; під час фіналізації документації повторних хмарних запитів не виконували.

## Архітектура та запуск

GitHub → Render Docker Web Service (Free, Frankfurt) → FastAPI + React production build в одному контейнері → Neon PostgreSQL.
Render завершує HTTPS та передає HTTP контейнеру. Telegram polling не запускається.
`Dockerfile.render` збирає frontend через Node (`npm ci`, `npm run build`), встановлює Python-залежності з constraints та виконує `pip check`.
Runtime містить app і frontend build; процес працює як `web`, UID 10001.
CMD: `python -m app.render_app`; окремого ENTRYPOINT немає. Uvicorn слухає `0.0.0.0:$PORT`, явно задано `workers=1`, незалежно від `WEB_CONCURRENCY`.
FastAPI віддає assets та SPA fallback, зберігаючи окремі API/health namespaces.
Startup перевіряє settings, TLS-конфігурацію й schema readiness; міграції та seed не запускаються.
Readiness timeout — 30 с, psycopg connect timeout — 10 с.

| Render setting | Підтверджене значення |
| --- | --- |
| Repository / Branch | `YaR200000/ai-saas-course` / `deploy/render` |
| Runtime / Region / Instance | Docker / Frankfurt / Free |
| Dockerfile Path / Build Context | `Dockerfile.render` / `.` |
| Docker Command override | Порожнє поле, override відсутній |
| PORT / workers | `10000` / `1` |
| Health Check Path | `/health` |
| Auto-Deploy | Off |
| Database | Neon; мінімальна runtime-роль `render_app` |

Подальший deployment виконується вручну після погодження; push документації не є deployment.
Документаційний HEAD може бути новішим за розгорнутий application commit.
Provision, Apply, ResumeAfter002 і seed повторно не виконувати.

## Environment variables без секретних значень

| Назва | Значення / вимога |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | Секретний runtime URI з захищеного сховища; `postgresql+psycopg`, `sslmode=verify-full&channel_binding=require`; owner URI не використовувати |
| `DATABASE_SSL_ROOT_CERT` | `/etc/ssl/certs/ca-certificates.crt`, задано Dockerfile |
| `API_ALLOWED_USER_ID` | `1`, внутрішній `users.id` demo-користувача |
| `ADMIN_USERNAME` | Секретне непорожнє значення, до 128 символів |
| `ADMIN_PASSWORD` | Секретне унікальне значення, 16–1024 символи |
| `ADMIN_SESSION_SECRET` | Секретне криптографічно випадкове значення, щонайменше 43 символи |
| `APP_PUBLIC_ORIGIN` | `https://ai-saas-course-30y5.onrender.com`, без кінцевого `/` |
| `APP_ALLOWED_HOSTS` | `ai-saas-course-30y5.onrender.com`, без схеми й пробілів |
| `PORT` | `10000` |
| `AI_ENABLED` | `false`; увімкнення AI в production заборонене валідацією |
| `ADMIN_SESSION_TTL_SECONDS` | Опційно, default `3600`, діапазон 60–86400 |

`GEMINI_API_KEY`, `LLM_API_KEY`, `BOT_TOKEN` цьому deployment не потрібні; `LLM_API_KEY` кодом не використовується.
`GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS`, `GEMINI_DAILY_LIMIT` залишаються defaults і валідовуються без SDK.
Не задавати `PG*` overrides. `.env` fallback відсутній; секрети не додавати в Git, логи, Docker ENV/build args чи `VITE_*`.
`.dockerignore` та явні COPY обмежують build context і вміст image.

## Захищене перенесення DATABASE_URL

Перенесення завершено; повторювати його для поточного deployment не потрібно.
Для майбутньої окремо погодженої операції використовується `scripts/Copy-NeonRuntimeForRender.ps1` у Windows PowerShell STA.
`-PreflightOnly` перевіряє ACL, offline policy, DPAPI, URI й production engine validator без cloud connection та доступу до clipboard.
Для копіювання потрібен `-ClipboardHistoryAndSyncDisabled` після вимкнення clipboard history/sync і сторонніх clipboard managers.
Helper передає URI валідатору через stdin, зберігає encoded password, змінює лише scheme на `postgresql+psycopg`, перевіряє точний clipboard readback і очищає свій URI протягом 90 с.
За redirected stdin очікування клавіші пропускається. URI вставляється лише в Render DATABASE_URL; credential store не перезаписується.
У разі аварійного завершення або невдалого cleanup clipboard потрібно очистити вручну. Секретні значення тут не наводяться.

## Health Check, авторизація та приймання

`GET /health` повертає `200 {"status":"ok"}` після успішного lifespan startup.
Це HTTP-життєздатність після початкової schema readiness, а не новий DB-запит при кожному виклику.
Render надсилає GET із Host домену сервісу (або verified custom domain, якщо він налаштований), очікує `2xx/3xx` за 5 с.
Без custom domain очікується `ai-saas-course-30y5.onrender.com`. Origin і cookie для GET `/health` не потрібні.
Exact Host/Origin, Fetch Metadata, CSRF, session auth і недовіра до forwarded headers збережені.

Підтверджено у хмарі користувачем:

- Render: **Your service is live**; startup та Neon DB readiness успішні.
- Публічний `/health`: `{"status":"ok"}`.
- GET `/api/transactions` без session: `401 Unauthorized`, `{"detail":"Authentication required"}`.
- Заголовки: `Cache-Control: no-store`, `Referrer-Policy: same-origin`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`.
- Браузерна авторизація успішна; React Dashboard показав три демонстраційні транзакції з Neon.
- Доходи **1200,00 UAH**, витрати **283,40 UAH**, баланс **916,60 UAH**.

Для майбутньої погодженої read-only перевірки: `curl.exe -i https://ai-saas-course-30y5.onrender.com/health`, аналогічний GET `/api/transactions` без cookie (401), прямий перехід у браузері та login без зміни даних.
Ці команди під час фіналізації не запускалися. Session cookie має Secure/HttpOnly/SameSite=strict; після restart потрібен повторний login.

## Оптимізація startup і результати тестування

При production `AI_ENABLED=false` Gemini SDK, LangGraph і пов'язані важкі модулі не імпортуються; дозволений локальний AI ініціалізує їх відкладено.
Production-заборону AI не послаблено. Нові startup logs містять лише фіксовані повідомлення, без env values, URI, ключів чи текстів винятків.

| Локальний Docker: 0.1 CPU, 512 MiB RAM, swap off, ізольована PostgreSQL | До | Після |
| --- | --- | --- |
| До відкриття порту | 81,5 с | 36,2 с |
| Пік RAM контейнера | ≈253 MiB | ≈163 MiB |

Це локальні виміри, не час хмарного startup. Перше нове повідомлення з'явилося приблизно через 1,6 с; OOM і перезапусків не було.
125 цільових regression-тестів пройдено: fresh-process import guard, production security, локальні Gemini/chat цикли через mock transport, `/health` та захищені API.
9 цільових тестів clipboard helper пройдено на синтетичних fixtures. Локально Render-подібний `/health` дав 200 приблизно за 5 мс, неправильний Host — 403, API без cookie — 401.
TLS/channel binding тестової БД та відсутність секретів у нових logs перевірено. Нові діагностичні Docker resources видалено.
Під час фінальної документації тести не повторювалися.

## Помилки deployment: факти та гіпотези

| Ситуація | Підтверджене | Межі висновку |
| --- | --- | --- |
| `DB_URL_INVALID` | Помилка парсингу URI зникла після виправлення clipboard helper; production validator проходить | Сама помилка не доводила відмову Neon чи неправильний пароль |
| PowerShell helper | Виправлено конфлікт case-insensitive `$Directory` switch із path variable; redirected stdin більше не блокує OLE; додано validator, точний readback та safe stage logs | Виправлення не перезаписує credentials/DPAPI store |
| Render hostname | Фактичний домен відрізнявся від початкового; APP_ALLOWED_HOSTS/APP_PUBLIC_ORIGIN виправлено | Неправильний Host дає 403, але причина конкретного health failure без Events не доведена |
| Startup timeout | Остання невдала спроба мала port-scan timeout без логів Uvicorn; локально існувала довга фаза імпортів | Точну першопричину всіх Render timeout не встановлено; CPU starvation/OOM залишалися гіпотезами |
| Зайві AI-імпорти | При вимкненому AI імпортувалися SDK/graph; відкладені імпорти зменшили локальні час і RAM | Успішний наступний deployment не доводить єдину причину попередніх timeout |
| Попередній `Invalid request` | Middleware відхиляє `Sec-Fetch-Site: cross-site` і чужий Origin | Перехід із зовнішнього сайту — імовірна причина; конкретні попередні request headers не зафіксовано |

## Порядок діагностики

1. Звірити commit, instance ID, timestamps та Render Events: build failure, port scan, HTTP health-check failure чи restart.
2. Перевірити Dockerfile Path, context, відсутність Command override, гілку й PORT без виведення env values.
3. Знайти послідовність `startup_imports_begin/complete`, `startup_settings_begin/complete`, `startup_lifespan_begin`, `startup_db_engine_begin/complete`, `startup_db_readiness_begin/complete`, `startup_ready` та Uvicorn bind.
4. Для port timeout перевірити CPU/RAM, OOM/exit code/restart events і проміжок без логів. Cached build не підтверджує runtime startup.
5. Для health failure отримати точний status/timeout, звірити Host. Для 403 перевірити Origin/Fetch Metadata без вимкнення middleware.
6. Для `DB_URL_INVALID` використати offline helper/production validator без друку URI та повторного Provision; для readiness failure перевірити дозволені DB error codes і сумісність схеми без автоматичних міграцій.

## Обмеження Free

Поточний demo використовує 0.1 CPU та 512 MB RAM. Free service засинає після 15 хв без вхідного трафіку; наступний запит спричиняє cold start.
Файлова система ephemeral, ресурси та місячні квоти обмежені; цей тариф призначений для навчального demo без production SLA.
Сесії й in-memory limits втрачаються після restart; фінансові дані та persistent actions/audit зберігаються в Neon.
`AI_ENABLED=false` — свідоме обмеження: restart-safe spending guard для production AI не реалізовано.

Офіційні джерела: [Docker](https://render.com/docs/docker), [port binding і HTTPS](https://render.com/docs/web-services), [Health Checks](https://render.com/docs/health-checks), [Free limitations](https://render.com/docs/free).
Підсумок і перевірка домашнього завдання: [lesson13-checkpoint.md](lesson13-checkpoint.md).
