# Урок 13: контрольна точка

Дата: 2026-12-06. Гілка: `deploy/render`. Це збереження незавершеної роботи, не дозвіл на deployment або повторний Provision.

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
- Виконано ОДНУ фактичну хмарну спробу Provision. Preflight пройдено. Збій на `role_update_attempt_started`; успішний commit не підтверджено.
- Read-only діагностика після збою: `render_app` залишається NOLOGIN, без адміністративних flags/memberships, без ownership; мінімальні privileges незмінні. RuntimeIdentity після невдалого Provision не запускалася.
- Кандидатні runtime credentials уже зашифровані й збережені ПОЗА репозиторієм у runtime DPAPI slot; збережено незмінний запис наміру Provision. ACL перевірено: поточний користувач і SYSTEM. Owner credentials/ACL незмінні.
- НЕ видаляти й НЕ перезаписувати slot або запис наміру. НЕ запускати Provision повторно, НЕ генерувати новий пароль автоматично.

## Перевірки

- До хмарної спроби: 121 унікальна цільова перевірка має успішний остаточний результат, включно з 25 локальними інтеграційними Provision-сценаріями. Два початкові mock-fixtures виправлено й повторено.
- Перевірено NOLOGIN → LOGIN на disposable PostgreSQL 17, реальний runtime TLS/read-only доступ, DPAPI-сумісність, ACL, збої запису, rollback, query cancellation, unknown commit, post-commit failures і блокування повторного Provision.
- Перевірка синтетичних секретів у stdout/stderr, Docker logs, тимчасових файлах і журналах пройдена.
- Раніше успішно виконано локальний production HTTPS smoke test та 92/47 цільових перевірок ResumeAfter002. Це не підтвердження успіху хмарного Provision.
- Локальний lab зупинено; Docker resources/volumes збережено. Повні backend/frontend suites під час контрольного збереження не повторювалися.

## Блокер і наступні дії

1. Neon відхиляє передані готові SCRAM/MD5 verifiers, тоді як локальний PostgreSQL їх приймає. Це документований блокер використаного механізму. Первинний SQL error було приховано захисним handler, тому точне повідомлення серверної відмови не збережене.
2. Окремо спроєктувати й погодити Neon-сумісне відновлення з наявними кандидатними credentials, без розширення privileges, автоматичної ротації або витоку в query history/logs. Поточний Provision не вважати готовим до повторного хмарного запуску.
3. Перед будь-якою новою хмарною зміною отримати окремий дозвіл, виконати read-only preflight та звірити збережений slot/intent. Після успішного відновлення виконати RuntimeIdentity.
4. Лише після успішного runtime-підключення окремо погодити перенесення runtime DATABASE_URL до Render Dashboard та deployment. Для застосунку потрібна схема URL `postgresql+psycopg`.

## Обмеження

- Production AI залишається вимкненим: `AI_ENABLED=false`.
- Локальні 121 тести не моделюють специфічні обмеження Neon на встановлення пароля. Не використовувати їх як дозвіл на нову хмарну спробу.
- PostgreSQL і filesystem не мають спільного атомарного commit. DPAPI cipher та durable intent передують зміні ролі; невизначений результат потребує read-only діагностики.
- DPAPI залежить від Windows-користувача/профілю/машини. Git checkpoint НЕ є резервною копією локального credential store; шифровані slots залишаються поза Git.
- Збережено погоджений реальний UPDATE(users.created_at), потрібний row locking; ізоляцію користувача забезпечує backend, не RLS.
- `.env`, `.tools`, DPAPI files, локальні журнали та чотири захищені untracked-файли не включаються до commit. Міграції 001–003 не змінено.

Джерело обмеження Neon: https://neon.com/docs/manage/roles#manage-roles-with-sql
