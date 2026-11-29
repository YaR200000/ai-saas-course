# Урок 11: стан Backend AI Assistant

Реалізовано фінансові owner-scoped read-only Tools, LangGraph workflow,
bounded Memory із UUID діалогів, Gemini Chat adapter з ручним function calling,
український системний промпт та POST /api/ai/chat.

HTTP-контракт, помилки, квоти й lifecycle: [docs/ai-chat-api.md](docs/ai-chat-api.md).
SDK/executor і signatures: [docs/gemini-chat.md](docs/gemini-chat.md).
Memory/commit point: [docs/chat-memory.md](docs/chat-memory.md).

Наступний блок — React AI Chat. Endpoint локальний, single-owner Bearer access;
frontend не може обирати owner, model чи Tools. Зберігати thread_id з успішної
відповіді; не робити автоматичних retries. На 404 пропонувати новий діалог.
На committed:true не повторювати повідомлення автоматично.

Необхідні чинні API_ALLOWED_USER_ID, ADMIN_PASSWORD та GEMINI_* settings.
Нових environment variables не додано. Секрети лише в серверному оточенні.
Реальних Gemini/Neon-запитів цей блок розробки не перевіряє.

Навчальні обмеження: один процес/worker, volatile memory, окремі provider
budgets Chat/Analysis, відсутні HTTP history/delete та відновлення UUID після
втрати першої відповіді. Production-ready multi-user deployment не заявляється.
