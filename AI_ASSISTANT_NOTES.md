# Урок 11: AI Assistant — Backend і React

Наступний backend-блок Controlled AI Actions описано в
[AI_ACTIONS_NOTES.md](AI_ACTIONS_NOTES.md). Він розширює Chat response полем
`actions`; React-картки та recovery реалізовано. Результати нижче стосуються уроку 11.

Реалізовано фінансові owner-scoped read-only Tools, LangGraph workflow,
bounded Memory із UUID діалогів, Gemini Chat adapter з ручним function calling,
український системний промпт та POST /api/ai/chat.

HTTP-контракт, помилки, квоти й lifecycle: [docs/ai-chat-api.md](docs/ai-chat-api.md).
SDK/executor і signatures: [docs/gemini-chat.md](docs/gemini-chat.md).
Memory/commit point: [docs/chat-memory.md](docs/chat-memory.md).

Реалізовано React AiChatPanel: ручне надсилання, продовження за серверним UUID,
новий діалог, безпечний текстовий рендер, перевірка HTTP-відповіді,
AbortController і guard проти застарілих відповідей/401. Локальна історія
обмежена 40 повідомленнями та очищається при зміні авторизації. Деталі й
команди Frontend-перевірок: [frontend/README.md](frontend/README.md).

Endpoint локальний, single-owner Bearer access;
frontend не може обирати owner, model чи Tools. Зберігати thread_id з успішної
відповіді; не робити автоматичних retries. На 404 пропонувати новий діалог.
На committed:true не повторювати повідомлення автоматично.

Необхідні чинні API_ALLOWED_USER_ID, ADMIN_PASSWORD та GEMINI_* settings.
Нових environment variables не додано. Секрети лише в серверному оточенні.
Локальні перевірки використовують mocked Gemini. Два окремі реальні запуски,
самостійно виконані користувачем, та їхні обмежені результати описано нижче.
Neon і реальні фінансові транзакції не використовуються.

Навчальні обмеження: один процес/worker, volatile memory, окремі provider
budgets Chat/Analysis, відсутні HTTP history/delete та відновлення UUID після
втрати першої відповіді. Production-ready multi-user deployment не заявляється.

Сценарій пам’яті: перше запитання надсилається без thread_id. Backend повертає
UUID, який React зберігає у state для наступних запитань (наприклад, «А
найбільші витрати за цей період?»). «Новий діалог», logout або зміна пароля
очищають локальну історію й UUID. Перезавантаження сторінки також починає
новий діалог: відновлення з browser storage немає. Старий серверний thread
доживає до TTL/cleanup, тому швидке створення діалогів може впертися у квоту.

Exactly-once delivery не забезпечено: втрата HTTP-відповіді чи browser abort
не доводять, що Backend не опублікував turn. За невизначеного результату або
committed:true немає автоматичного повтору; інтерфейс просить почати новий
діалог. Пам’ять тимчасова та процесна: запускати лише один Backend worker.

Попередня перевірка Frontend на HEAD 47cd313 з поточними змінами: **96 passed, 0 failed,
0 skipped**, включно з **30 AI Chat-тестами**; Vite 7.3.8 production build
успішний (42 modules transformed). У test output залишилися два повідомлення
Vite про зайнятий HMR-порт 24678, без падінь тестів. Попередня повна Backend
регресія — 492 passed, 0 failed, 9 skipped; тут її не повторювали.

State/request logic перевірено mock fetch та керованими promises: UUID,
історія, loading/error, подвійний submit, logout/зміна пароля, запізнілі
200/401, abort, deadline, контрольовані й невизначені помилки. React SSR
перевіряє початковий UI та escaping повідомлень. Загальний suite охоплює
чинні Analysis, CRUD, Dashboard і локальний proxy. На тому етапі реальних браузерних
перевірок кліків, фокуса, responsive geometry й змонтованих React effects
не проводили; SSR/controller-тести їх не замінюють. Захищені browser-mock
файли не використовуються як основа Chat-тестів і не змінювалися.

## Фінальна перевірка 2026-11-29, HEAD 812a3d8

Гілка ai/memory-tools і локальний origin/ai/memory-tools вказують на 812a3d8.
Три функціональні коміти підтверджено локально: e2f1eac (Tools), 47cd313
(Backend Chat/Memory), 812a3d8 (React Chat). Нових Git-записів під час цієї
перевірки не виконували.

Підсумок фактично виконаних перевірок (без повторного запуску для оновлення
цієї документації):

| Перевірка | Результат |
|---|---|
| Backend regression | 501 passed, 0 failed, 0 skipped, 2252 warnings |
| PostgreSQL | 9 успішних сценаріїв, уже включених до 501 Backend-тесту |
| Frontend | 96 passed, 0 failed, 0 skipped |
| Edge headless/CDP | 11 успішних автоматизованих сценаріїв із mocked Gemini |
| Docker | Python 3.12.16; build, pip check та ключові імпорти успішні |
| Зовнішній лабораторний harness | 45 offline-сценаріїв пройшли, 0 failed, 0 skipped |
| Повний Live Gemini Smoke Test | Не пройдено; реальну інтеграцію end-to-end не підтверджено |

### Backend і PostgreSQL

Фінальна згрупована Backend-регресія: **501 passed, 0 failed, 0 skipped,
2252 warnings**, 39.77 с. Це попередній набір 492+9 із увімкненими дев’ятьма
PostgreSQL-сценаріями. Warnings — deprecation у pytest-asyncio loop-policy
API та Google GenAI typing API; їх не приховували глобальними фільтрами.

Перед тестами перевірено Docker identity: ai-saas-postgres-lesson11,
postgres:17, running, bind лише 127.0.0.1:55433 → 5432. SQL identity:
lesson11_tools_test, lesson11_test, server port 5432, version_num 170012.
Credentials отримано з погодженого тестового контейнера в пам’ять процесу,
без виведення чи запису до документації; передано лише дочірньому pytest через
LESSON11_TEST_DATABASE_URL. DATABASE_URL та інші DB opt-ins вилучено з його
оточення. Neon і .env не використовувалися.

Усі **9 PostgreSQL-сценаріїв пройшли**: точні фінансові агрегати/owner/date/
залишок категорій, детермінований top, READ ONLY та statement_timeout перед
фінансовим SELECT для трьох Tools, відхилення запису (25006), серверний
timeout (57014), окремий application deadline, cancellation та відновлення
пулу/успішний наступний Tool. Тести створювали й видаляли тільки унікальні
lesson11_tools_* schemas. Після suite набір цих схем відновлено до початкового;
SHA256 знімка information_schema.columns для public не змінився. Міграції та
записи у public не виконувалися. Погоджений контейнер лишився запущеним.

### Справжній браузер

Використано встановлений **Microsoft Edge 158.0.4370.45**, headless/CDP,
і вбудований WebSocket наявного Node 24.11.1; нових пакетів не встановлювали.
Завантажувався production dist останнього успішного Vite build. Стенд:
справжній FastAPI, auth, ChatMemory/StateGraph/FinancialToolExecutor,
тимчасова in-memory SQLite із синтетичними 0.10 + 0.20 та справжній GenAI SDK
із httpx.MockTransport. Реальний Gemini не викликався. Browser-запити поза
loopback-стендом блокувалися через CDP; окремий профіль Edge мав також proxy
на закритий loopback endpoint для зовнішнього трафіку.

**11 автоматизованих сценаріїв пройшли, 0 failed:**

| Сценарій | Фактична перевірка |
|---|---|
| Dashboard + Chat | React UI і синтетична таблиця завантажені |
| Авторизація | Вхід через існуючу форму; Chat стає доступним |
| Перше повідомлення | Без thread_id; справжній Tool повернув 0.30 UAH |
| Продовження | Надіслано отриманий UUID; mock LLM бачить попереднє запитання |
| Loading + double submit | aria-busy і лише один HTTP-запит після повторних submit |
| Новий діалог | Історія порожня; наступний POST знову без thread_id |
| Logout під час запиту | Після завершення worker історія не відновилась, введення заблоковано |
| Контрольовані помилки | SDK-mocked 429 і transport timeout показані українською |
| Невизначений результат | Пошкоджена HTTP-відповідь після обробки turn; сліпий повтор заблоковано |
| Desktop 1440×1000 | Немає горизонтального overflow сторінки, screenshot перевірено |
| Mobile 390×844 | Немає горизонтального overflow сторінки, screenshot перевірено |

Це браузерний DOM/React-effects smoke test, а не тільки SSR. Дії автоматизовані
через CDP DOM events, не ручна перевірка фізичної клавіатури/екранного читача.
Контекстна відповідь синтетична: підтверджено передачу історії, а не якість
міркування реального Gemini. Невизначений результат у браузері інжектовано
пошкодженням відповіді, не фізичним обривом мережі. Browser harness відключав
локальне admission metering для послідовного smoke run; production budgets
не змінювалися й перевірені Backend-тестами.

Захищені browser-mock файли не імпортували й не використовували як основу цього стенда.
Допоміжні скрипти, browser-results.json, desktop.png та mobile.png залишено в
ігнорованому .tools/lesson11-final-check/, окремий тестовий профіль — там само.
Стенд FastAPI та запущений тестовий Edge завершені. Артефакти не є частиною PR.

### Docker / Linux Python 3.12

Після окремого явного погодження мережевого завантаження виконано build
наявного Dockerfile без зміни pins: **успішно**. Образ
ai-saas-course-lesson11-check:812a3d8, Python **3.12.16**; базовий
python:3.12-slim digest:
sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016.
Використано official PyPI, wheels only і constraints-runtime.txt.

Контекст був мінімальною копією лише Dockerfile, requirements/constraints та
tracked app-файлів у .tools/lesson11-final-check/docker-context: .env,
захищені файли, .venv, node_modules та історія Git не передавалися Docker.
Початкові спроби упаковки контексту не вдалися через Windows buildx/sandbox
temp-path; після переходу до доступного каталогу build пройшов.

Build-time та повторний runtime `pip check`: **No broken requirements found**.
В одноразовому контейнері `--network none --read-only`, без credentials,
з entrypoint python перевірено імпорти StateGraph, InMemorySaver, Google GenAI,
FastAPI, SQLAlchemy, Pydantic, aiogram і модулів API/Graph/Memory/adapter/executor.
Версії: langgraph 1.2.24, checkpoint 4.3.2, google-genai 1.75.0,
fastapi 0.163.1, sqlalchemy 2.1.8, pydantic 2.13.5, aiogram 3.31.0.
Одноразовий контейнер автоматично видалено; production-контейнери не запускали.
Збірка перевіряє Linux wheels/imports, не live Gemini чи production deployment.

### Зовнішній harness і два реальні Gemini-запуски

Harness розміщено поза репозиторієм:
`C:\Users\Шостак\ai-saas-langgraph-lab\live-chat-smoke-20261129`.
Його фінальна офлайн-перевірка: **45 passed, 0 failed, 0 skipped** — попередні
24 сценарії та 21 новий діагностичний сценарій. Реальних зовнішніх HTTP-запитів
під час цих перевірок не було. Перевірено нормалізацію allowlisted помилок,
32 KiB application buffer/analysis limit, відкидання синтетичних секретів,
відсутність retries/fallback/redirects, ліміти 6 для Live та 1 для Diagnostic,
блокування наступної генерації й cleanup. Порівняння через SDK/MockTransport
підтвердило структурну незмінність першого payload до/після розширення та між
режимами, нормалізуючи лише дату системного промпту. Це не серверна валідація
payload. Один SyntaxWarning походив від імпорту архівної версії harness.

Обидва реальні запуски користувач виконав самостійно на синтетичних даних
в ізольованій SQLite :memory:, з моделлю **gemini-3.8-flash**, без fallback:

| Запуск | Фактичні HTTP-спроби генерації | Відповідь провайдера | Локальний HTTP | Підсумок |
|---|---:|---|---|---|
| Live (ліміт 6) | 1 | HTTP 400; точну причину не встановлено | 503 | failed, failure_code=http_error; Tool calls відсутні |
| Diagnostic (ліміт 1) | 1 | HTTP 503, error_status=UNAVAILABLE | 503 | failed, failure_code=http_503; Tool calls відсутні |

Для Diagnostic: error_reason=UNKNOWN, field_violation_category=other,
provider_request_accepted=false, smoke_completed=false,
blocked_generation_dispatches=0. Зупинка відбулася вже після першої помилки,
тому жодної наступної відправки не було і блокування лімітом не знадобилося.
В обох запусках підтверджено production_lifespan_not_started=true,
dotenv_not_loaded=true, cleanup memory_sdk/http_clients/sqlite=true та
warnings_count=0. У двох задокументованих запусках сумарно дві HTTP-спроби.
API-ключі, headers, сирі provider responses/exceptions не збережено в нотатках.

**Повноцінний Live Gemini Smoke Test не пройдено.** Tool calls, ініційовані
реальним Gemini, відповідь за фактичними результатами Tools і продовження
діалогу з тим самим thread_id через реального провайдера не підтверджені.
Ці сценарії підтверджені лише локально з MockTransport/fake LLM.
HTTP 503 UNAVAILABLE не є остаточним підтвердженням правильності payload,
чинності API-ключа або доступності моделі та не встановлює причину попереднього
HTTP 400. Діагностику вирішено завершити без додаткових реальних запитів.

### Вимоги уроку та залишкові межі

| Вимога | Підтвердження |
|---|---|
| AI Chat | POST /api/ai/chat, Backend tests і Edge smoke |
| Короткострокова пам’ять | InMemorySaver, bounded turns/checkpoints, TTL/quota tests |
| Продовження діалогу | UUID/history regression і браузерний continuation із mock LLM; реальний провайдер не підтверджений |
| Три read-only Tools | Allowlist/executor, SQLite та всі 9 PostgreSQL-сценаріїв |
| Український системний промпт | Окремий chat_prompt.py і контрактні тести; live instruction following не перевірено |
| Логування без секретів | Safe error codes, sanitization/tracing regressions; у smoke logs тільки фіксовані chat_operation_failed |
| Frontend | Попередній suite 96/0/0 і build; тепер 11 реальних браузерних сценаріїв |
| Щонайменше два коміти | Три функціональні коміти, локальна origin tracking ref збігається з HEAD |
| Документація | HTTP, Memory, SDK/dependencies, Frontend README і ці нотатки |

Локальні перевірки реалізації пройшли; працездатність end-to-end із реальним
Gemini не підтверджена. Pull Request має явно містити цю межу перевірки,
а не заявляти про успішний Live Smoke Test.
Зберігаються навчальні межі: один worker/single owner, volatile memory,
втрата UUID після reload, відсутність exactly-once delivery та shared quotas
між процесами. Ручну accessibility-перевірку фізичною клавіатурою та екранним
читачем не проводили. Реальні LangSmith/Neon інтеграції не запускалися.
