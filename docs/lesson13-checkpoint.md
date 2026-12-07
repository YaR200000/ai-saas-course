# Урок 13: контрольна точка

Дата: **07.12.2026**. Гілка: `deploy/render`. Урок завершено в погодженому обсязі deployment із вимкненим production AI.
Розгорнутий application commit: `2f2ad74aabd19408e84135885c5b5da44b0abf58`.
URL: https://ai-saas-course-30y5.onrender.com. Render Free, Frankfurt, Docker Web Service: **Your service is live**.
Хмарні результати підтверджені користувачем; фіналізація документації не виконувала нових deployment чи запитів до Neon.
Історія підготовки й runtime recovery нижче не є інструкцією повторювати Provision.

## Виконано

- Підготовлено Dockerfile.render, FastAPI + React production build, HTTPS/session/CSRF/Host/Origin захист, health endpoint та ізольовані smoke/lab сценарії.
- Додано psycopg 3/libpq з перевіркою фактичного TLS, verify-full, явним CA та channel_binding=require; asyncpg не послаблює вимоги binding.
- Підготовлено SecureString/current-user Windows DPAPI wrapper, перевірку ACL, окремі owner/runtime slots та заборону перезапису.
- В ізольованій Neon застосовано baseline і незмінені міграції 001–003, виконано demo seed та створено мінімальну runtime-роль. Виправлено search_path runner і перевірено ResumeAfter002.

## Фактичний стан Neon і Provision

- Погоджений ізольований проєкт: `ai-saas-render-demo`; старий проєкт не використовувався.
- Остання read-only перевірка: PostgreSQL 17.12, фактичний клієнтський TLS, verify-full та channel_binding=require; schema readiness успішний.
- Схема: 5 таблиць, 28 constraints, 12 indexes, 3 користувацькі тригери. Version trigger, audit protections та confirmed-event uniqueness збережено.
- Лише синтетичні дані: 1 користувач, 3 категорії, 3 транзакції. Дохід 1200,00 грн; витрати 283,40 грн; баланс 916,60 грн. `API_ALLOWED_USER_ID=1`.
- Проєкт ID `withered-glade-11873301`; branch production / `br-crimson-scene-bgpwqzyy`; direct endpoint `ep-frosty-dawn-bgjw627n.c-9.eu-central-1.aws.neon.tech`, database neondb.
- Первісна одноразова спроба Provision із готовим SCRAM verifier не завершила автентифікацію. Після окремих погоджень виконано тимчасове SQL-встановлення пароля зі збереженням NOLOGIN, одноразовий офіційний Neon CLI Reset, захищене збереження нового URI та окреме ввімкнення LOGIN.
- ЗАРАЗ `render_app` має LOGIN і NOINHERIT, без адміністративних flags/memberships, ownership application objects та CREATE у public. Мінімальні ефективні privileges незмінні, включно зі 184 column checks; UPDATE/DELETE/TRUNCATE audit events відсутні.
- Реальне read-only RuntimeIdentity успішне: session_user=current_user=render_app, фактичний клієнтський TLS, verify-full, channel_binding=require, schema readiness, API_ALLOWED_USER_ID=1 та баланс 916,60 грн підтверджено. Підключення закрито.
- Активний runtime DPAPI slot містить актуальні перевірені credentials. Попередній кандидатний slot збережено окремим історичним артефактом зі звіренням hash та ACL; encrypted CLI response backup також поза Git. ACL: лише поточний користувач і SYSTEM. Owner credentials незмінні.
- Старий `runtime.provision-state.json` залишено незмінним: він свідомо блокує старий Provision. НЕ повторювати Provision, НЕ видаляти й НЕ перезаписувати історичні артефакти.

## Перевірки

- До хмарної спроби: 121 унікальна цільова перевірка має успішний остаточний результат, включно з 25 локальними інтеграційними Provision-сценаріями. Два початкові mock-fixtures виправлено й повторено.
- Перевірено NOLOGIN → LOGIN на disposable PostgreSQL 17, реальний runtime TLS/read-only доступ, DPAPI-сумісність, ACL, збої запису, rollback, query cancellation, unknown commit, post-commit failures і блокування повторного Provision.
- Перевірка синтетичних секретів у stdout/stderr, Docker logs, тимчасових файлах і журналах пройдена.
- Раніше успішно виконано локальний production HTTPS smoke test та 92/47 цільових перевірок ResumeAfter002. Це не підтвердження успіху хмарного Provision.
- Локальний lab зупинено; Docker resources/volumes збережено. Повні backend/frontend suites під час контрольного збереження не повторювалися.
- Додаткові 4 цільові owner recovery тести пройдено: distinct approvals, temporary NOLOGIN → reset fixture → LOGIN → RuntimeIdentity, блокування повтору та unknown commit. Попередні 121 локальні перевірки не моделювали специфічне обмеження Neon на готові verifiers.
- Під час підготовки до Render нові Neon-запити та повні suites не виконувалися. Дві offline approval перевірки повторно пройдено; синтаксис clipboard helper перевірено без копіювання секрету. Git/secret audit виконується перед commit; результат push повідомляється окремо.

## Завершене відновлення

1. Історичний блокер SCRAM обійдено погодженим офіційним CLI Reset; runtime реально працює. Новий Provision не потрібен.
2. Runtime DATABASE_URL перенесено через виправлений DPAPI→clipboard helper. Credentials у Git відсутні.
3. Render deployment та браузерне приймання завершено. Не повторювати Apply, ResumeAfter002, seed або Provision. Startup лише перевіряє schema readiness.

## Фінальне приймання та домашнє завдання

| Критерій за наявними матеріалами уроку | Результат |
| --- | --- |
| GitHub → Docker Web Service на Render | Виконано; Dockerfile.render, context `.`, Command override відсутній, Auto-Deploy Off |
| Запуск HTTP-сервера | Виконано; `0.0.0.0:10000`, один worker, startup/readiness успішні |
| Production env та PostgreSQL | Виконано; Neon runtime-role, verify-full, channel binding; секрети поза Git |
| Public HTTPS URL та Health Check | Виконано; `/health` → `{"status":"ok"}` |
| Захищений API | GET `/api/transactions` без session → 401, `{"detail":"Authentication required"}` |
| Авторизація і React Dashboard | Виконано; три демонстраційні транзакції з Neon |
| Контрольні фінансові дані | 1200,00 UAH доходів; 283,40 UAH витрат; 916,60 UAH баланс |
| Захисні заголовки | Підтверджено no-store, same-origin referrer policy, nosniff, DENY |
| LLM key / production AI | Свідомий погоджений виняток: `AI_ENABLED=false`; ключ не потрібен, production AI не активовано |
| Інструкції, env без секретів, діагностика, обмеження | Оновлено в [deploy.md](deploy.md) |

Первинний повний текст домашнього завдання в репозиторії не знайдено. Таблиця звіряє наявні deployment-критерії та підтвердження користувача; буквальна відповідність невідомим додатковим вимогам не заявляється.
Перелічені deployment-критерії виконані; production AI не видається за перевірений у хмарі.

## Фінальні цільові перевірки й оптимізація

- 125 regression-тестів пройдено: fresh-process import guard при production AI off навіть із тестовим key, локальний AI через mock transport, production security, health та захищені API.
- 9 цільових тестів clipboard helper пройдено на синтетичних fixtures.
- При 0.1 CPU / 512 MiB RAM та окремій локальній PostgreSQL: startup **81,5 → 36,2 с**, пік RAM **≈253 → ≈163 MiB**. Це локальні виміри, не хмарні метрики.
- Host/Origin/Fetch Metadata/session/CSRF, TLS і channel binding не послаблено. Нові startup logs — фіксований текст без секретів; OOM/restarts у локальній перевірці відсутні.
- Clipboard commit: `a1ee61c8f1ea902c8b6207fbac3485e382ea0e78`; startup commit: `2f2ad74aabd19408e84135885c5b5da44b0abf58`. Обидва раніше pushed до `origin/deploy/render` зі звіренням HEAD.
- Нові діагностичні Docker resources видалено; історичні lab artifacts не слід плутати з ними. Тести під час документаційної фіналізації не повторювалися.
- `DB_URL_INVALID` усунено після виправлення helper; виправлено PowerShell variable collision, clipboard readback та фактичний Render hostname. Безумовні важкі AI-імпорти усунено.
- Точну першопричину всіх Render timeout не встановлено. Невідповідність Host як причина конкретного health failure та зовнішній перехід із `Sec-Fetch-Site: cross-site` як причина попереднього `Invalid request` залишаються гіпотезами. Деталі — у [deploy.md](deploy.md).

## Наступна дія

Підготувати PR `deploy/render` → `main` для review та погодженого merge, після чого повернутися до екзаменаційного проєкту №2 (захист 15.12.2026).
Новий deployment, повторний Provision/Apply/ResumeAfter002/seed і зміни зовнішніх наставницьких документів не потрібні для цього завершення.

## Обмеження

- Production AI залишається вимкненим: `AI_ENABLED=false`.
- Локальні 121 тести не моделюють специфічні обмеження Neon на встановлення пароля. Не використовувати їх як дозвіл на нову хмарну спробу.
- PostgreSQL і filesystem не мають спільного атомарного commit. DPAPI cipher та durable intent передують зміні ролі; невизначений результат потребує read-only діагностики.
- DPAPI залежить від Windows-користувача/профілю/машини. Git checkpoint НЕ є резервною копією локального credential store; шифровані slots залишаються поза Git.
- Збережено погоджений реальний UPDATE(users.created_at), потрібний row locking; ізоляцію користувача забезпечує backend, не RLS.
- Free Render призначений для навчального demo: cold start, ephemeral filesystem та обмежені ресурси. Restart скидає sessions, rate limits і LangGraph memory; persistent actions/audit залишаються в PostgreSQL. Paid AI не вмикати без restart-safe budget guard.
- Raw SQL hash guards залежать від line endings checkout: перед майбутнім maintenance runner на іншій ОС окремо перевірити manifest, не редагуючи старі міграції. Це не startup dependency Docker app.
- `.env`, `.tools`, DPAPI files, локальні журнали та чотири захищені untracked-файли не включаються до commit. Міграції 001–003 не змінено.

Джерело обмеження Neon: https://neon.com/docs/manage/roles#manage-roles-with-sql
