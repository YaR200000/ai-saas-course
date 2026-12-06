# Урок 13: контрольна точка

Дата: 2026-12-06. Гілка: `deploy/render`. Попередній checkpoint: `6d6d68a450bd67b6c0028cff70b0a86f0778ab91`. Neon runtime-автентифікацію успішно завершено; Render ще НЕ розгорнуто. Поточний дозвіл: документація, локальні перевірки та commit/push. Перенесення секрету й deployment потребують наступного погодження.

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

## Завершене відновлення і наступні дії

1. Історичний блокер SCRAM обійдено погодженим офіційним CLI Reset; runtime реально працює. Новий Provision не потрібен.
2. Використати точні параметри та env із [deploy.md](deploy.md), звірити фактичний Render hostname.
3. Після окремого погодження перенести runtime DATABASE_URL через підготовлений DPAPI→clipboard helper; лише схема URI змінюється на `postgresql+psycopg`. Clipboard ще не заповнювався.
4. Окремо погодити перший Render deployment та HTTPS acceptance checks. Не запускати Apply, ResumeAfter002, seed або Provision. Startup лише перевіряє schema readiness.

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
