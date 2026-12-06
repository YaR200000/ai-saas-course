# Урок 13: Render deployment

Neon runtime-автентифікацію завершено; Render deployment ще НЕ виконувався. Інструкцію застосовувати лише після окремого погодження перенесення секретів і запуску.

## Архітектура і готовність

GitHub → Render Web Service → `Dockerfile.render` → один Docker container: FastAPI + React production build → Neon PostgreSQL → public HTTPS URL. Gemini в production вимкнений.

Dockerfile: Node stage (`npm ci`, `npm run build`), Python stage з constraints і `pip check`, копіювання app та frontend/dist, UID 10001, CMD `python -m app.render_app`. Один worker слухає `0.0.0.0:$PORT`. FastAPI обслуговує static files і SPA fallback із виключенням API/health. Proxy headers не приймаються на довіру; Host, Origin, session і CSRF перевірки збережено. Startup перевіряє schema readiness, не виконує міграції.

`.dockerignore` виключає .env, .tools, Git, tests, local dependencies і захищені файли; COPY явно обмежений app та frontend build. Секрети не передавати як build args, Docker ENV або VITE_*.

`.env.example` містить placeholders; `APP_ENV=local` є локальним default. У Render явно встановити production. Не імпортувати робочий .env. Windows `.tools` CA path не використовувати в Linux image.

Neon: `ai-saas-render-demo`, project `withered-glade-11873301`, branch production / `br-crimson-scene-bgpwqzyy`, direct endpoint `ep-frosty-dawn-bgjw627n.c-9.eu-central-1.aws.neon.tech`, database neondb. `render_app` має LOGIN без адміністративних flags/memberships, ownership та CREATE у public. Schema readiness, мінімальні ACL, TLS і channel binding підтверджено реальним runtime-підключенням. Дані: user id=1, 3 категорії, 3 транзакції; дохід 1200,00 грн, витрати 283,40 грн, баланс 916,60 грн. Деталі — [checkpoint](lesson13-checkpoint.md). Старий Provision, Apply, ResumeAfter002 і seed НЕ повторювати.

## Точні параметри Web Service

| Поле | Значення |
| --- | --- |
| Source | Git Provider → GitHub → `YaR200000/ai-saas-course` |
| Branch | `deploy/render` |
| Name | `ai-saas-render-demo` або доступне унікальне ім'я |
| Language / Runtime | Docker |
| Region | Frankfurt |
| Root Directory | порожньо: корінь репозиторію |
| Dockerfile Path | `./Dockerfile.render` |
| Docker Build Context | `.` |
| Docker Command override | порожньо: використати CMD image |
| Build / Start / Pre-deploy commands | окремо не задавати; міграції не запускати |
| Instance | Free для навчального demo |
| Health Check Path | `/health` |
| Auto-Deploy | Off |
| Disks / Render Postgres | не створювати: використовується Neon |

Звірити фактичний призначений Render hostname з APP_PUBLIC_ORIGIN та APP_ALLOWED_HOSTS. Public URL поки не підтверджено. **Deploy web service запускає перший build/deployment навіть за Auto-Deploy Off: поки не натискати.** Для вже створеного сервісу env можна зберегти через Save only без deployment.

## Environment variables

| Назва | Значення / вимога |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | `<RUNTIME_URI_FROM_DPAPI>`; `postgresql+psycopg`, role render_app, погоджений direct endpoint, neondb, `sslmode=verify-full&channel_binding=require` |
| `DATABASE_SSL_ROOT_CERT` | `/etc/ssl/certs/ca-certificates.crt`; уже задано Dockerfile |
| `API_ALLOWED_USER_ID` | `1`: внутрішній users.id |
| `ADMIN_USERNAME` | `<ADMIN_USERNAME>`, непорожнє, до 128 символів |
| `ADMIN_PASSWORD` | `<UNIQUE_ADMIN_PASSWORD>`, 16–1024 символів; окремий від DB password |
| `ADMIN_SESSION_SECRET` | `<RANDOM_SESSION_SECRET>`, щонайменше 43 символи, криптографічно випадковий |
| `APP_PUBLIC_ORIGIN` | `https://<ACTUAL_SERVICE_HOST>.onrender.com`, без кінцевого /, path або query |
| `APP_ALLOWED_HOSTS` | `<ACTUAL_SERVICE_HOST>.onrender.com`, lowercase, без схеми або пробілів |
| `PORT` | `10000` |
| `AI_ENABLED` | `false` |
| `ADMIN_SESSION_TTL_SECONDS` | опційно `3600`, допустимо 60–86400 |

Секретні значення вводити лише в Render Dashboard, не показувати screenshots значень. `GEMINI_API_KEY` зараз не додавати: production AI вимкнений, ключ не потрібен. `LLM_API_KEY` кодом не використовується. `BOT_TOKEN` не потрібен Web Service. `GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS`, `GEMINI_DAILY_LIMIT` залишити defaults. Не задавати PG* overrides. Неправильні env блокують startup; .env fallback відсутній. Вимогу уроку про LLM key пояснює вимкнений AI; оплачуваний ключ не додається без потреби.

## Одноразове перенесення DATABASE_URL

Поки НЕ виконано. Після окремого погодження:

1. На довіреному Windows-комп'ютері вимкнути Clipboard history та Sync across devices у Settings → System → Clipboard, сторонні clipboard managers і screen recording. Не запускати під debugger/trace. Clipboard доступний локальним програмам; DPAPI не захищає секрет після копіювання.
2. Відкрити офіційний Render Dashboard по HTTPS і підготувати поле Value саме для DATABASE_URL. Не використовувати owner URI або .env import.
3. Із кореня репозиторію у звичайній інтерактивній консолі виконати:

```powershell
powershell.exe -STA -NoProfile -ExecutionPolicy Bypass -File .\scripts\Copy-NeonRuntimeForRender.ps1 -ClipboardHistoryAndSyncDisabled
```

Helper перевіряє ACL та offline allowlist через чинний wrapper, розшифровує runtime slot у пам'яті, вимагає verify-full і змінює лише scheme на `postgresql+psycopg`. Немає cloud-запитів, .env fallback, plaintext files, URI в argv/stdout/stderr або змін credential store.

4. Вставити один раз **лише в Render DATABASE_URL**, повернутися в консоль і натиснути будь-яку клавішу. Clipboard очищається, якщо ще містить цей URI; timeout 90 секунд. За помилки очищення — очистити вручну. Раптове завершення процесу/живлення може обійти finally: після відновлення очистити clipboard. Не використовувати Win+V.
5. Для наявного сервісу обрати Save only до дозволу на deployment. У формі створення нового сервісу не натискати Deploy до погодження env і hostname.

## Acceptance checks після погодженого deployment

- Потрібний commit, успішний Docker build, секретів немає в logs. `/health` → 200 після readiness.
- HTTPS, login, Secure/HttpOnly/SameSite cookie, CSRF та exact Host/Origin. Без session фінансові GET/POST/DELETE та AI недоступні; неправильний Origin/CSRF відхиляється.
- React reload/deep link працює; невідомий `/api/...` повертає API error, а не SPA HTML. Frontend build не містить ключів.
- Після входу доступний user id=1, баланс 916,60 грн. Перша перевірка read-only; mutation smoke потребує окремого погодження. AI не робить оплачуваних запитів.
- Після restart потрібний новий login; дані й readiness відновлюються з Neon. Міграції та seed повторно не запускаються.

Free instance має cold start після простою та ephemeral filesystem; підходить для домашнього завдання, не для гарантованого production SLA. Restart скидає sessions, in-memory rate limits та InMemorySaver; persistent actions/audit залишаються в DB. Розподілені sessions/rate limits і restart-safe AI budget — майбутні покращення.

Офіційні джерела: [Docker](https://render.com/docs/docker), [Web Services / PORT](https://render.com/docs/web-services), [env / Save only](https://render.com/docs/configure-environment-variables), [Auto-Deploy / skip render](https://render.com/docs/deploys), [Free limitations](https://render.com/docs/free).
