# Урок 12 — Controlled AI Actions

## Фінальний аудит і приймання

Повторний повний backend: 670 passed, 9 skipped, 3247 warnings, 102.15 с;
усі створені тестові схеми очищено, public column metadata не змінилася.
Окремий lesson11 run: 21 passed, 0 failed/skipped, 83 warnings — це дев'ять
PG-сценаріїв плюс 12 guard-перевірок. Контейнер lesson11 запущено за дозволом;
точний binding/SQL identity/version підтверджені, credentials/config не змінені.
Guard-функції approved_url/verify_identity/pg_lab не змінено. У deadline-тесті
додано prewarm connection перед незмінним бюджетом 100 ms: два попередні cold
runs завершувалися до виконання SQL-проби. Assertions і deadline не послаблено.

Review знайшов дефект: один recovery UUID із 404 або тимчасовою помилкою
переривав відновлення наступних UUID. Тепер відновлення незалежне; 404 прибирає
лише недоступний ID, тимчасова помилка зберігає його для ручного GET.
Дві нові frontend-регресії пройшли. Остаточний frontend: 114 passed, 0 failed/skipped.
Відсутній/заблокований sessionStorage не залишає UI busy й не надсилає POST.
Actual browser/screenshots run: 1 passed, 12 warnings; шість реальних UI captures
у temp, не mockups. Наявні сценарії reload/unknown-result/logout пройшли.

Класифікація всіх 3247 warnings:

| Джерело/тип | Кількість |
|---|---:|
| pytest-asyncio get_event_loop_policy, DeprecationWarning | 2125 |
| pytest-asyncio set_event_loop_policy, DeprecationWarning | 1062 |
| Google GenAI _UnionGenericAlias, DeprecationWarning | 1 |
| test_migration.py Result.tuples(), SADeprecationWarning | 54 |
| test_transaction_migration.py Result.tuples(), SADeprecationWarning | 4 |
| pytest cache directory permissions, PytestCacheWarning | 1 |

Deprecation API вже існували; нові async-тести збільшують частоту цих самих
попереджень. Нових категорій витоків від Actions не виявлено. ResourceWarning,
unawaited coroutine, unclosed connection warnings — 0. Масові dependency
оновлення не виконувалися. Cache warning — локальна інфраструктура, не продукт.

Detect-secrets сканує всі candidate files (tracked diff і нові implementation
files, без чотирьох protected untracked). Чотири findings — явно синтетичні
тестові поля в ai-actions.test.js, test_disposable_pg.py,
test_disposable_runner.py, test_gemini_chat_client.py. Фактичного DPAPI-пароля
в кандидатах немає. DPAPI-файл знаходиться поза repository; sandbox може
забороняти DPAPI, тому runner потребує дозволеного процесу поточного Windows user.

Docker build наявного Dockerfile успішний, tag ai-saas-course:lesson12-audit,
image sha256:fc0a2f8185536ff13a1cc1f818ff39ae6a096d1e4586c6c6bd1f43c0a345b1c6.
Використано мінімальну temp-копію Dockerfile/requirements/constraints/app,
без .env/Git/credentials. Network build окремо дозволений; production containers
не запускались. Початковий друк build log мав Windows encoding error;
cached повтор підтвердив exit code 0. Dockerfile виконує pip check під час build.

Screenshots: C:/Users/Шостак/AppData/Local/Temp/pytest-of-Шостак/pytest-4/test_react_actions_postgres0/screenshots/
01-dashboard-chat.png, 02-pending-create.png, 03-pending-category.png,
04-confirmed.png, 05-cancelled.png, 06-mobile.png. Візуально перевірено реальний UI;
на mobile таблиця має власний горизонтальний scroll, сторінка без overflow.
Temp-артефакти можуть бути очищені ОС або наступними pytest runs.

Рекомендація: готово до reviewer approval та підготовки PR, не до автоматичного
production rollout. Live Gemini/Neon не перевірені. Дев'ять skipped у повному
run покриті окремим успішним lesson11 run, а не переозначені як passed.

Пропоновані commits:
1. `feat: persist controlled AI actions with atomic confirmation and audit`
   app/, migration003, backend service/graph tests, adapted existing backend tests.
2. `feat: add AI action confirmation cards and persistent recovery`
   frontend/src/, package manifest, frontend unit tests та course test runner.
3. `test: verify controlled actions against isolated PostgreSQL and browser`
   disposable guards/runner/DPAPI, conftest, browser integration, lesson11 test prewarm.
4. `docs: document controlled actions contracts and acceptance results`
   README, frontend README, AI notes та docs/ai-chat-api.

PR title: `Add user-confirmed AI financial actions with audit and recovery`

PR description:
> AI can propose income/expense creation and category changes, but financial
> writes require explicit authenticated confirmation. Persistent actions use
> row locks, transaction versions, atomic audit and idempotent decisions.
> React cards support expiry, cancellation, uncertain-result recovery and
> dashboard refresh. Migration 003 is prepared and tested only on disposable
> PostgreSQL; it has not been applied to Neon.
>
> Validation: backend 670 passed; separate lesson11 suite 21 passed;
> frontend 114 passed; actual React/FastAPI/PostgreSQL browser integration
> passed; Docker build and secret review passed. Full backend retains 9 skips
> for the separately verified lesson11 environment. No live Gemini calls.

Демонстрація: запустити тільки synthetic disposable-стенд, увійти тестовим
admin credential, отримати create proposal, показати відсутність запису до
confirm, підтвердити й показати list/summary; скопіювати ID, запропонувати
category change; показати cancel, reload recovery та immutable audit.
Не використовувати Neon або справжні фінансові дані для навчального demo.

## Реалізація та гарантії

Гілка `ai/controlled-actions`, базовий HEAD `ee5c381`.
AI intent → persistent pending action → окремий клік користувача → backend
validation → financial change + status + audit → commit → dashboard refresh.
Міграцію 003 застосовано лише в унікальних disposable-схемах тестів. Neon та
робоча `.env` не використовувалися. Commit/push/merge не виконувалися.

`create_transaction` та `update_category` у Gemini лише формують валідовані
intents. Вони не відкривають фінансових сесій. Публікація batch із `created`
audit відбувається після успішного graph run. Невдалий graph не публікує actions.
Confirm/cancel не є model-facing tools. Текст «підтверджую» нічого не виконує.
Немає довільного SQL, видалення або масових змін. Read-only tools, budgets,
bounded memory, tracing policy та lifecycle уроку 11 збережені.

Для update потрібен явний transaction_id користувача; вибір за сумою/датою
заборонений. Dashboard показує ID у розкривному блоці рядка з полем для копіювання.
Змінюється тільки category_id конкретної операції, не глобальна Category.name.

## Моделі й міграція

`ai_pending_actions`: UUID id; owner_id FK; серверні thread_id/turn_id та
intent_index; action_type; payload_version; нормалізований JSONB payload;
status; target_transaction_id; expected_transaction_version; before_snapshot;
result_transaction_id/result_snapshot; created_at/expires_at/resolved_at;
безпечний error_code. Статуси: pending, confirmed, cancelled, failed.

UNIQUE(owner_id, turn_id, intent_index) та перевірка повторного batch забезпечують
дедуплікацію одного turn. Різні intents/turns з однаковим payload не зливаються.
Thread UUID є кореляцією, не FK на volatile memory. Historical transaction IDs
не мають FK, що блокував би звичайний DELETE фінансового запису.

`ai_action_audit_log`: action/owner FK, timestamp, event_type, actor_type,
серверний request_id, from/to status, error_code, мінімальні before/after snapshots.
Події created/confirmed/cancelled/failed/error. Частковий unique index дозволяє
тільки один confirmed event на action. Triggers забороняють UPDATE/DELETE/TRUNCATE.
Секрети, prompt, provider responses та SQL exception text не записуються.
Audit містить приватні фінансові snapshots; доступ обмежений власником.

`migrations/003_ai_actions.sql`: одна транзакція, lock_timeout=5s,
statement_timeout=30s; нові таблиці/CHECK/FK/UNIQUE/indexes; transactions.version
BIGINT NOT NULL DEFAULT 1 та BEFORE UPDATE trigger OLD.version+1.
Trigger охоплює Core SQL, no-op UPDATE та ABA-зміни. Existing INSERT сумісні;
старі фінансові значення не переписуються. Startup лише читає catalog і відхиляє
схему без 002/003. Перевіряє також enabled trigger bodies та success index.

## Атомарність і конкуренція

Confirm/cancel використовують owner-scoped SELECT FOR UPDATE action row.
Confirmed/confirm та cancelled/cancel ідемпотентні й не дублюють фінансову зміну
або audit. Інші термінальні переходи — 409 з error audit.
Update блокує ціль власника, перевіряє expected version і виконує conditional UPDATE.
Створення використовує спільний create_transaction_in_session без власного commit.

Фінансовий крок — у SAVEPOINT. Financial change, confirmed/result і success audit
належать одній outer transaction. Audit INSERT failure відкочує також фінансову
зміну. Контрольована доменна відмова виходить із SAVEPOINT перед failed/audit.
Непередбачена SQL/connection/audit помилка відкочує outer transaction; невизначений
commit не перекласифіковується як failed. Persistent GET дозволяє перевірити результат.
За недоступної БД гарантувати DB audit цієї помилки неможливо; operational log
містить лише безпечний event code.

Admission серіалізовано users FOR NO KEY UPDATE: немає count/insert гонки,
зберігається сумісність із FK KEY SHARE фінансового INSERT.
Обмеження: 3 intents на turn, 20 pending на власника, TTL 30 хвилин за DB clock.
Список — до 20 записів і 128 KiB компактного UTF-8 JSON. Якщо byte cap спрацював,
решта доступна після опрацювання попередніх і повторного GET; cursor поки немає.
Legacy description snapshot обрізається до 2000 символів із description_truncated.
Фінансовий description не змінюється.

Expiry матеріалізується при рішенні або наступній публікації batch власника:
failed/expired. Read-only GET може повернути pending із минулим expires_at;
UI забороняє таке підтвердження. Retention термінальних actions/audit потребує
окремої політики; квота обмежує pending, а не всю історію.

## HTTP-контракт

Усі Actions routes: loopback/Host/Origin/Sec-Fetch-Site checks, Bearer auth,
owner тільки з API_ALLOWED_USER_ID, no-store. Auth передує UUID/query/body parsing.
Будь-який непорожній request body, навіть {}, заборонений. Невідомі query-поля
відхиляються. Confirm/cancel ніколи не приймають змінений payload.

| Метод | Маршрут | Успіх |
|---|---|---|
| GET | /api/ai/actions?status=pending | 200, масив ActionResponse; без query теж pending |
| GET | /api/ai/actions/{action_id} | 200, ActionResponse |
| POST | /api/ai/actions/{action_id}/confirm | 200, confirmed ActionResponse |
| POST | /api/ai/actions/{action_id}/cancel | 200, cancelled ActionResponse |

Приклад pending create:

```json
{
  "action_id":"6728f900-5ad2-4b0c-b460-cd3d5d859562",
  "action_type":"create_transaction",
  "status":"pending",
  "payload_version":1,
  "payload":{"type":"expense","amount":"125.50","category":"Кава","description":"Ранкова кава","date":"2026-12-05"},
  "before":null,
  "result":null,
  "created_at":"2026-12-05T10:00:00Z",
  "expires_at":"2026-12-05T10:30:00Z",
  "resolved_at":null,
  "error_code":null
}
```

Update payload: {"transaction_id":"9007199254740993","category":"Продукти"}.
Before містить id/type/amount/date/category/description/description_truncated/
currency/version. Result update — такий самий snapshot із новою category/version;
result create — чинний TransactionResponse (id, created_at, date, type, amount,
category, description, currency). Результат зберігається після видалення операції.

ID/version — рядки. Type income/expense. Amount — додатний десятковий текст,
до 9999999999.99, максимум два знаки; Decimal → NUMERIC(12,2), UAH.
Category 1–100, description 1–2000 після trim, без NUL; date — справжня YYYY-MM-DD.
Payload version наразі 1. Строгі schemas забороняють зайві поля.

Чужий/відсутній action — однаковий 404 action_not_found. 422: invalid_action_id,
invalid_query/body_not_allowed. 409: action_conflict/expired/stale_transaction/
target_unavailable/invalid_action_payload. Формат: {"detail":{"code":"expired"}}.
401/503 auth і 403 local-access зберігають чинні формати.
503 рішення: {"detail":{"code":"action_unavailable","outcome_unknown":true}}.
У цьому випадку перевірити той самий ID через GET, без нового intent/повторного POST.

Chat response тепер має рівно answer, thread_id, actions. Actions — масив до 3
серверних ActionResponse, навіть read-only відповідь містить actions: [].
Frontend validator оновлено; тимчасову несумісність попереднього блоку усунено.
LLM prose не є джерелом фінансових полів або статусу картки.

## React і recovery

AiActionCard відображає тип/суму/дату/категорію/опис, status, expiry; для update —
ID і стару/запропоновану категорії. React escaping, без HTML/Markdown injection.
Після confirmed стара категорія позначається як «Категорія до зміни».
Обидві кнопки блокуються під час рішення; синхронний controller admission і
спільний App admin gate захищають до наступного React render.
Auth-generation та AbortController відкидають stale success/401 після logout.
Немає оптимістичного фінансового запису та автоматичного повторного confirm.

Після login/reload відновлюється pending list. Втрата Chat-відповіді також
ініціює read-only recovery. Перед рішенням у sessionStorage зберігається тільки
UUID (до 20), без credentials/payload. Це дозволяє після reload перевірити
confirmed/cancelled, яких уже немає у pending list. Logout очищає UI, але
незавершений recovery ID зберігається до наступного авторизованого GET.
Якщо storage недоступне, фінансовий POST не надсилається.
Після невизначеного POST або 409 виконується один GET того самого ID; якщо GET
не вдався, confirm блокується й доступна ручна «Перевірити стан».

Confirmed викликає App.refresh/financialRevision: list/summary reload та stale
Analysis. Dashboard refresh failure не змінює confirmed на failed; показується
окреме повідомлення й кнопка повторного читання dashboard. Старий pending list
не може понизити вже confirmed картку до pending. Chat reset не скасовує actions.

## Ізоляція PostgreSQL та відновлення автентифікації

Контейнер ai-saas-postgres-test, postgres:17, лише 127.0.0.1:55432 → 5432,
database expense_test, role expense_tester, фактична версія 170012.
tests/disposable_pg.py перевіряє точні host/port/database/role, наявність пароля,
відсутність URL options, явний disposable opt-in та SQL identity/version
до CREATE SCHEMA. Кожен тест — унікальна expense_test_* схема. Наявний cleanup
видаляє тільки створену fixture схему. Guard уроку 11 не змінено.

Причина 28P01: пароль Docker Env не проходив фактичну SCRAM-автентифікацію ролі
через host port. URL password roundtrip коректний; прямий asyncpg.connect із
окремими параметрами також відхилив пароль. Походження розбіжності Env/SQL-role
не встановлено. Внутрішній psql працював через уже наявний loopback trust.

Після окремого дозволу користувача змінено тільки пароль expense_tester:
криптографічний secrets.token_urlsafe, docker exec -i psql \password через stdin.
psql шифрує пароль client-side; пароль не потрапляє в argv або plaintext SQL.
Нову автентифікацію через 127.0.0.1:55432 та identity підтверджено.
pg_hba, SCRAM, privileges, Docker Env, container/volumes не змінювалися.

Пароль захищений current-user Windows DPAPI у temp-файлі поза репозиторієм.
Runner читає DPAPI або явно переданий EXPENSE_TEST_DATABASE_URL з disposable=yes;
без них відмовляється працювати, не використовує застарілий Docker Env.
Файл може бути видалений ОС; тоді потрібні явні чинні test credentials.
Повторна ротація --repair-password — лише за окремою авторизацією, не звичайний запуск.
Runner прибирає production DB/Gemini/Bot variables у child, не читає .env,
редагує секрети з output і перевіряє до/після public column metadata та набір
тестових схем. SQL-пароль і URL ніде не записуються відкритим текстом.

## Фактичне тестування

27 Actions PostgreSQL-сценаріїв включають усі початкові 24 плюс конкурентну
pending-квоту, контрольовану помилку після INSERT/SAVEPOINT і збереження legacy
фінансового рядка міграцією 003.

Окремий об'єднаний PG/browser run: 74 passed, 0 failed/skipped, 727 warnings.
Frontend без початкових untracked mocks: 112 passed, 0 failed/skipped.
Production Vite build успішний, 45 modules. Unit guards/runner/resources:
24 passed, 0 failed/skipped, 82 warnings.
Остаточна повна backend-регресія: 670 passed, 0 failed, 9 skipped,
3247 warnings, 90.54 с. Runner підтвердив очищення створених тестових схем
та незмінність public column metadata до/після запуску.
Набори перетинаються: не підсумовувати їх як унікальні тести.

Actual headless Edge/CDP тест використовує React, чинний Vite proxy, FastAPI,
справжній PostgreSQL, ChatMemory/graph/executor і synthetic model. Перевірено
create/category/cancel, double click, lost-response GET recovery, refresh error,
pending reload, expiry, mobile overflow та logout. DB assertions: 2 фінансові
операції, 24.60 доходу, рівно 3 confirmed audits, жодної pending action.
Browser outbound requests блокуються поза loopback-стендом. Скрипти в repository
не залежать від початкових browser-mock*. Тимчасові browser profile — поза repo.

Виправлення, знайдені PG-тестами: tgenabled::text (asyncpg повертає char як bytes),
два точні еквівалентні defaults version (1 та '1'::bigint), sequence синтетичного
seed після явних category IDs. Assertions не послаблювалися.

Команди з кореня, project Python:

```powershell
.\.venv\Scripts\python.exe scripts/run_disposable_tests.py -q --tb=short --disable-warnings
.\.venv\Scripts\python.exe scripts/run_disposable_tests.py tests/test_ai_actions_postgres.py tests/test_migration.py tests/test_transaction_migration.py tests/test_transaction_backend_pg.py tests/test_transaction_delete_pg.py tests/test_expense_storage.py tests/test_actions_browser_pg.py -q --tb=short --disable-warnings
.\.venv\Scripts\python.exe -m pytest tests/test_disposable_pg.py tests/test_disposable_runner.py tests/test_test_resources.py -q --disable-warnings
```

Із frontend:

```powershell
& '..\.tools\node-v24.11.1-win-x64\node.exe' tests/run-course-tests.mjs
& '..\.tools\node-v24.11.1-win-x64\node.exe' node_modules/vite/bin/vite.js build
```

npm run test:course — той самий явний repository manifest. Загальний npm test
включає початковий untracked browser-mock.test.js і не використовується як
відтворюваний результат цього блоку. Protected файли не змінені.

Warnings: Google GenAI typing / pytest-asyncio loop policy deprecations.
Frontend друкував HMR port 24678 already in use без падіння тестів.
9 PG-тестів уроку 11 skipped: окремий ai-saas-postgres-lesson11 зупинений,
його точний endpoint/identity та credentials потребують окремого запуску/перевірки.
Не вважати ці тести успішними. Live Gemini і production Neon не перевірялися.

## Обмеження та майбутнє застосування 003 до Neon

Chat залишається single-worker із volatile memory. DB actions та memory не
мають спільного commit: lost response/cancellation можуть залишити persistent
пропозицію без Chat turn; pending GET є recovery. Chat committed стосується
лише memory, не фінансового commit. Повтор нового Chat запиту — новий intent;
exactly-once між незалежними повідомленнями не заявляється.
Audit append-only не захищає від адміністратора, який може видалити trigger.
Retention, cursor pagination та повна multi-user identity — окремі завдання.

Перед майбутнім production rollout: окреме явне погодження; backup/restore plan;
read-only перевірка чинних 001/002, типів, constraints, обсягу таблиці та прав
на DDL/triggers; review SQL003 і lock window. Міграцію застосовувати вручну
погодженим оператором у maintenance window, без startup automation. Після commit
перевірити constraints/triggers/readiness та збереження даних, тоді запускати
сумісні backend/frontend і робити окремо погоджені smoke checks. При невдачі
до COMMIT відкотити транзакцію; після COMMIT не виконувати сліпий DROP із втратою
аудиту — використовувати погоджений recovery/forward-fix план.
У межах цього завдання жодного з цих production-кроків не виконано.

## Exact commit file manifest

```text
AI_ACTIONS_NOTES.md
AI_ASSISTANT_NOTES.md
README.md
app/ai_action_http.py
app/ai_action_schemas.py
app/ai_actions.py
app/api.py
app/chat_graph.py
app/chat_http.py
app/chat_memory.py
app/chat_prompt.py
app/chat_tool_executor.py
app/chat_types.py
app/gemini_chat_client.py
app/models.py
app/schema_readiness.py
app/transactions.py
docs/ai-chat-api.md
frontend/README.md
frontend/package.json
frontend/src/AiActionCard.jsx
frontend/src/AiActionsPanel.jsx
frontend/src/AiChatPanel.jsx
frontend/src/App.jsx
frontend/src/aiActionRequest.js
frontend/src/aiChatRequest.js
frontend/src/api.js
frontend/src/components.jsx
frontend/src/styles.css
frontend/tests/actions-browser-integration.mjs
frontend/tests/ai-actions.test.js
frontend/tests/ai-chat.test.js
frontend/tests/run-course-tests.mjs
migrations/003_ai_actions.sql
scripts/run_disposable_tests.py
scripts/windows_test_secret.py
tests/conftest.py
tests/disposable_pg.py
tests/test_actions_browser_pg.py
tests/test_ai_action_service.py
tests/test_ai_actions.py
tests/test_ai_actions_postgres.py
tests/test_chat_tools_postgres.py
tests/test_disposable_pg.py
tests/test_disposable_runner.py
tests/test_gemini_chat_client.py
tests/test_transaction_backend_pg.py
```
