# Урок 11: AI Assistant — Backend і React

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
Реальних Gemini/Neon-запитів цей блок розробки не перевіряє.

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

Перевірка Frontend на HEAD 47cd313 з поточними змінами: **96 passed, 0 failed,
0 skipped**, включно з **30 AI Chat-тестами**; Vite 7.3.8 production build
успішний (42 modules transformed). У test output залишилися два повідомлення
Vite про зайнятий HMR-порт 24678, без падінь тестів. Попередня повна Backend
регресія — 492 passed, 0 failed, 9 skipped; тут її не повторювали.

State/request logic перевірено mock fetch та керованими promises: UUID,
історія, loading/error, подвійний submit, logout/зміна пароля, запізнілі
200/401, abort, deadline, контрольовані й невизначені помилки. React SSR
перевіряє початковий UI та escaping повідомлень. Загальний suite охоплює
чинні Analysis, CRUD, Dashboard і локальний proxy. Реальних браузерних
перевірок кліків, фокуса, responsive geometry й змонтованих React effects
не проводили; SSR/controller-тести їх не замінюють. Захищені browser-mock
файли не використовуються як основа Chat-тестів і не змінювалися.
