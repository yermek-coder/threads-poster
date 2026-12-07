# Threads Poster — спецификация (v1)

Личный инструмент: подключить 2–N своих Threads-аккаунтов через официальный OAuth (своё Meta-приложение,
use case «Access the Threads API»), массово загружать готовые текстовые посты в очередь с точным временем,
автоматически публиковать. Позже — официальный парсинг (keyword_search, profile_discovery).

## Цепочки (длинные сообщения)
- Строка `+++` внутри поста делит его на части; часть N публикуется ответом (`reply_to_id`) на часть N-1.
  Части длиннее 500 символов планер разбивает сам. До 25 частей.
- Каждая часть — строка в `posts` (`root_id`, `position`). `POST /api/posts/bulk` принимает `replies: [text]`,
  список отдаёт корневые посты с вложенным `replies`.
- Части уходят по одной за тик, без минутной паузы аккаунта. Отмена части отменяет следующие,
  повтор/перенос поднимает их вместе с ней.
- Нужно право `threads_manage_replies`; аккаунты, подключённые без него, надо переподключить.

## Стек
- `backend/` — Python 3.12, FastAPI, SQLAlchemy 2 (sync — проще), SQLite, APScheduler (in-process, BackgroundScheduler),
  httpx, cryptography (Fernet), pydantic-settings. Uvicorn **ровно 1 worker** (планировщик внутри процесса).
- `frontend/` — Next.js 15 (App Router, TypeScript, Tailwind), `output: "standalone"`.
- Деплой: docker compose (project `threads-poster`), сервер ARM64. Снаружи доступен только frontend (порт 3000);
  Next.js проксирует `/api/*` на backend через `rewrites` (`BACKEND_URL`, по умолчанию `http://backend:8000`).
  Поэтому всё same-origin, cookie простые.

## Окружение (`.env` в корне, пример в `.env.example`)
```
APP_PASSWORD=            # единый пароль на UI
SECRET_KEY=              # для подписи сессии и Fernet-шифрования токенов (любая длинная строка; Fernet-ключ выводим через sha256)
PUBLIC_BASE_URL=https://threads.example.com   # без слеша в конце
THREADS_APP_ID=
THREADS_APP_SECRET=
THREADS_SCOPES=threads_basic,threads_content_publish,threads_manage_replies,threads_keyword_search
DEEPSEEK_API_KEY=        # для AI-этапа парсера
DATABASE_URL=sqlite:////data/app.db
TZ_DISPLAY=Asia/Almaty   # только как дефолт для UI
```
Redirect URI = `${PUBLIC_BASE_URL}/api/auth/threads/callback`.

## Аутентификация в UI
- `POST /api/login {password}` → сравнение через `hmac.compare_digest`; ставит cookie `session`
  (itsdangerous TimestampSigner, httpOnly, Secure если PUBLIC_BASE_URL https, SameSite=Lax, 30 дней).
- `POST /api/logout`, `GET /api/me` → `{authenticated: bool}`.
- Все `/api/*` кроме login/me/oauth-callback/meta-webhooks требуют сессию (401 иначе).
- Простой rate limit на login (в памяти: 10 попыток / 10 мин на IP, IP из `X-Forwarded-For` первый).

## Threads OAuth
- `GET /api/auth/threads/start` (нужна сессия) → генерит `state`, кладёт в подписанную cookie `oauth_state` (10 мин),
  302 на `https://threads.net/oauth/authorize?client_id=..&redirect_uri=..&scope=..&response_type=code&state=..`.
- `GET /api/auth/threads/callback?code&state` (сессия тоже должна быть) → проверка state →
  `POST https://graph.threads.net/oauth/access_token` (form: client_id, client_secret, grant_type=authorization_code, redirect_uri, code)
  → short-lived token → `GET https://graph.threads.net/access_token?grant_type=th_exchange_token&client_secret=..&access_token=..`
  → long-lived (`expires_in` ~60 дней) → `GET https://graph.threads.net/v1.0/me?fields=id,username,name,threads_profile_picture_url,threads_biography`
  → upsert Account по threads_user_id → 302 на `/accounts?connected=<username>`; при ошибке 302 на `/accounts?error=<msg>`.
  Учти: Meta иногда дописывает `#_` к code — обрезать.
- Обновление токенов: ежедневная задача — для активных аккаунтов, где токен старше 24ч и истекает < 30 дней:
  `GET https://graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=..`.
- `POST /api/meta/uninstall`, `POST /api/meta/delete` — заглушки 200 (логируют), без сессии.

## Модель данных (SQLite)
- `accounts`: id, threads_user_id (unique), username, name, avatar_url, access_token_enc, token_expires_at (UTC),
  token_refreshed_at, scopes, is_active, created_at, last_error.
- `posts`: id, account_id (FK), text (≤500 символов — лимит Threads), scheduled_at (UTC, aware), status
  (`scheduled` | `publishing` | `published` | `failed` | `canceled`), attempts, last_error, container_id,
  threads_media_id, permalink, published_at, batch_id (nullable, строка — группа массовой загрузки), created_at, updated_at.
- Даты в API — ISO 8601 UTC с `Z`. Фронт показывает в локальной TZ браузера.

## Публикация
- Шаг 1: `POST https://graph.threads.net/v1.0/{threads_user_id}/threads` (params: media_type=TEXT, text, access_token) → `id` (container).
  Сохранить container_id сразу (чтобы при повторе не создавать дубль, если контейнер уже есть и не опубликован — можно переиспользовать).
- Шаг 2: `POST https://graph.threads.net/v1.0/{threads_user_id}/threads_publish` (creation_id, access_token) → `id` (media).
- Шаг 3 (не критично): `GET /v1.0/{media_id}?fields=permalink` → permalink.
- Ошибки Graph: тело `{"error": {"message", "code", ...}}` — сохранять message в last_error.
- Лимит: 250 публикаций / 24ч на аккаунт. `GET /v1.0/{uid}/threads_publishing_limit?fields=quota_usage,config` — показываем в UI аккаунтов.

## Планировщик
- Каждые 20 с: атомарно «захватить» посты `status='scheduled' AND scheduled_at <= now` (UPDATE ... SET status='publishing'
  WHERE id=? AND status='scheduled' — проверять rowcount), публиковать по одному, последовательно.
- Посты аккаунта не чаще 1 в 60 с (если два поста на одно время — второй ждёт следующего тика).
- Ошибка: attempts += 1; если attempts < 3 и ошибка не «невосстановимая» (токен невалиден code 190, текст слишком длинный)
  → вернуть `scheduled`, scheduled_at = now + 2^attempts минут; иначе `failed`.
- При старте приложения: посты, зависшие в `publishing`, у которых нет threads_media_id → вернуть в `scheduled`
  (container_id переиспользовать).
- Пост с `scheduled_at` в прошлом более чем на 6 часов при старте — НЕ публиковать автоматически, пометить `failed`
  с ошибкой «пропущено время (сервер был недоступен)» — пользователь сам нажмёт «повторить».

## API для фронта (все JSON, префикс `/api`)
- `GET /accounts` → `[{id, username, name, avatar_url, token_expires_at, is_active, last_error, stats: {scheduled, published, failed}}]`
- `GET /accounts/{id}/limit` → `{quota_usage, quota_total}`
- `DELETE /accounts/{id}` → удаляет аккаунт; его `scheduled` посты → `canceled`.
- `GET /posts?status=&account_id=&limit=200&offset=0` → `{items:[Post], total}`; сортировка: scheduled по scheduled_at asc, остальные desc.
- `POST /posts/bulk` body `{posts:[{account_id, text, scheduled_at}]}` → валидация всех (текст 1..500, время в будущем ≥ now-1мин,
  аккаунт активен); если хоть один невалиден — 422 со списком `{index, error}`; иначе создаёт всё в одной транзакции с общим batch_id.
- `PATCH /posts/{id}` `{text?, scheduled_at?, account_id?}` — только для scheduled/failed/canceled (failed/canceled → становится scheduled, attempts=0).
- `POST /posts/{id}/cancel`, `POST /posts/{id}/publish-now` (ставит scheduled_at=now, status scheduled), `DELETE /posts/{id}` (не для published).
- `GET /health` → `{ok:true}` (без сессии).
- Post: `{id, account_id, account_username, text, scheduled_at, status, attempts, last_error, permalink, published_at, batch_id, created_at}`

## Фронт (Next.js)
Минималистичный, аккуратный UI, тёмная/светлая тема по системе, русский язык интерфейса.
- `/login` — поле пароля.
- Middleware: если нет cookie `session` → редирект на `/login` (настоящая проверка — на бэке; при 401 от API тоже редирект).
- `/accounts` — карточки аккаунтов (аватар, @username, срок токена, квота, счётчики), кнопка «Подключить аккаунт Threads»
  (обычная ссылка на `/api/auth/threads/start`), «Отключить». Показ `?connected=` / `?error=` баннером.
  Подсказка: аккаунт должен быть добавлен как Threads Tester и принять приглашение.
- `/planner` — массовая загрузка:
  1. textarea, посты разделяются строкой `---` (настраиваемо: `---` или пустая строка-разделитель двойным переносом);
  2. выбор аккаунта (или «чередовать между выбранными аккаунтами»);
  3. время: «начало» (datetime-local) + интервал (мин) + случайный разброс ±N мин;
     опционально в начале блока строка `@2026-12-01 10:30` задаёт точное время этому посту (перекрывает авто-расчёт);
  4. «Предпросмотр» → таблица: №, аккаунт (select), время (datetime-local, редактируемое), текст (textarea), счётчик символов
     (красный > 500), удалить строку;
  5. «Поставить в очередь» → `POST /api/posts/bulk`, ошибки подсвечивать по index.
- `/queue` — таблица постов с фильтрами (статус, аккаунт), группировка по дням, действия: редактировать (inline модалка),
  отменить, опубликовать сейчас, повторить (для failed), удалить, ссылка на permalink. Автообновление каждые 15 с.
- Навигация: Очередь / Планер / Аккаунты / Выйти.

## Docker
- `backend/Dockerfile` (python:3.12-slim, multi-arch), `frontend/Dockerfile` (node:22-alpine, standalone).
- `docker-compose.yml` в корне (базовый, локально): services `backend` (volume `data:/data`, без ports, сеть `internal`),
  `web` (сеть `internal`, публикует `127.0.0.1:3000:3000`), лимиты: backend 0.5 CPU / 384M, web 0.5 CPU / 384M,
  `restart: unless-stopped`, healthchecks.
- `docker-compose.server.yml` (overlay для сервера): web получает `container_name: threads-poster-web`, `ports: !reset []`,
  и дополнительно сеть external `edge` (name из `EDGE_NETWORK`). Запуск: `docker compose -f docker-compose.yml -f docker-compose.server.yml up -d`.

## Парсер
- Темы (`parse_topics`): поисковые запросы, аккаунт, интервал, окно тишины (в `TZ_DISPLAY`), фильтры, промпт и критерии.
  Планировщик раз в минуту запускает активные темы, у которых подошло время.
- Поиск: `GET /v1.0/keyword_search`, до `PARSER_MAX_PAGES` (3) страниц на запрос, пока на странице всё новое.
  Лимит Meta: 2200 запросов за 24 часа на пользователя. Нужно право `threads_keyword_search`; без одобрения Meta
  поиск идёт только по постам самого аккаунта. После смены `THREADS_SCOPES` аккаунты надо переподключить.
- Этап 1 (без AI): ответы, длина, цитаты, дубли текста, стоп-слова и regex, опционально похожесть на эталон
  (по словам и их частям; порог 0 = выключено). Для казахского нет морфологии, слова сравниваются в точной форме.
- Этап 2 (DeepSeek, `DEEPSEEK_MODEL`, thinking выключен): прошедшие этап 1 сохраняются как `pending` и
  классифицируются, не больше `PARSER_MAX_AI_PER_RUN` за запуск; остаток ждёт следующего. Если API недоступен,
  посты остаются `pending`; плохой ответ на конкретный пост — `error`, до 3 попыток.
- Удаление и очистка постов оставляют запись `deleted` без содержимого, чтобы пост не нашёлся снова.
- `POST /api/parser/topics/{id}/run` отвечает 202 и работает в фоне; UI следит за `is_running`.
