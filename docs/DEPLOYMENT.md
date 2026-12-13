# Запуск MAI-Agent на другом ПК

Подробная инструкция, как развернуть MAI-Agent с нуля на новой машине (Windows, Linux или macOS). Всё приложение — Backend, Hermes (через ACP), веб-интерфейс и PostgreSQL — работает в Docker Compose. На хосте нужен только Docker; Python/Node не требуются, так как сборка происходит внутри контейнеров.

## Что будет запущено

| Сервис | Образ | Порт на хосте | Назначение |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | — | PostgreSQL и pgvector во внутренней сети данных |
| `backend` | собирается из `backend/` | — | FastAPI, транспорт Web/Telegram ↔ Hermes по ACP и встроенный MCP-сервер |
| `hermes` | профиль из `backend/` | — | Hermes ACP без сетевого интерфейса |
| `hermes-egress` | собирается из `backend/` | — | шлюз к модели и приватному сокету Backend |
| `frontend` | собирается из `frontend/` | `127.0.0.1:5173` | nginx и веб-чат |

Базовый Compose рассчитан на локальную работу. Для общего стенда используйте [внешний профиль с HTTPS и раздельными ролями PostgreSQL](EXTERNAL_PERIMETER.md). Для работы с FastAPI или PostgreSQL с хоста явно подключите `compose.dev.yml`. Он публикует порты только на loopback.

Hermes Agent 0.19 запускается в отдельном контейнере. Backend общается с ним по ACP через Unix-сокет. Шлюз передаёт запросы к модели по HTTPS и связывает Hermes с MCP через отдельный приватный сокет Backend.

Целевая архитектура (sessionless): **Hermes — единственный агент**. Web и Telegram передают сообщения Backend, а Backend связывает их с нативными сессиями Hermes. Профиль из образа обновляется при запуске, история и память сохраняются в томе `hermes_state`. Ключ модели доступен только шлюзу.

## Требования к машине

- Docker Desktop (Windows/macOS) или Docker Engine + Compose plugin (Linux), версия Compose v2.
- Доступ в интернет (сборка образов, вызовы LLM API `api-ai.mai.ru`).
- ~10–15 ГБ свободного места, 4+ ГБ RAM для комфортной сборки.
- Свободный порт 5173 для локального веб-чата. Для внешнего профиля нужен HTTPS-порт.
- Опционально для тестов: Python 3.12+ (unit-тесты и E2E-скрипт).

## Шаг 1. Клонирование репозитория

Основная ветка — `master` (единственная «боевая»; рабочие ветки создаются от неё).

```powershell
git clone https://github.com/MegaIgorek228/MAI-Agent.git
cd MAI-Agent
```

Для разработки создайте собственную ветку от `master`, например:

```powershell
git switch -c fixes/<название-задачи>
```

## Шаг 2. Файл окружения `.env`

В корне лежит `.env.example`. Создайте на его основе локальный файл (он в `.gitignore`, в репозиторий не попадает):

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
# Linux/macOS
cp .env.example .env
```

Минимум, что нужно поменять:

| Переменная | Что сделать | Зачем |
|---|---|---|
| `LLM_API_KEY` | вставить ключ MAI API (`api-ai.mai.ru`) | чат с ассистентом и анализ документов; без него приложение поднимется, но ИИ-функции не будут работать |
| `POSTGRES_PASSWORD` | задать своё случайное URL-безопасное значение | пароль БД подставляется в строку подключения (по умолчанию `change_me`) |

Авторизации нет (sessionless-архитектура): `JWT_SECRET_KEY` больше не требуется.

Опциональные:

- `TELEGRAM_BOT_TOKEN` — токен бота; polling выполняется **только** Backend (в Hermes Telegram-канал отключён). Пустое значение — Telegram просто не стартует.
- `AI_API_CA_BUNDLE` — путь к CA-цепочке внутри контейнера, если `api-ai.mai.ru` использует внутренний сертификат: `AI_API_CA_BUNDLE=/app/certs/mai-api-ca-chain.pem`. В каталоге `certs/` (монтируется в `/app/certs`) уже лежит готовая цепочка; в публичных сетях обычно достаточно оставить пустым.
- `HERMES_MODEL` — по умолчанию `deepseek-v4.1-flash`; `HERMES_REASONING_EFFORT=low`.

Пример минимального `.env`:

```ini
APP_ENV=development
POSTGRES_DB=mai_backend
POSTGRES_USER=mai_agent
POSTGRES_PASSWORD=<свой-пароль>
LLM_API_KEY=<ключ MAI API>
HERMES_MODEL=deepseek-v4.1-flash
HERMES_REASONING_EFFORT=low
TELEGRAM_BOT_TOKEN=
```

## Шаг 3. Сборка и запуск

```powershell
docker compose up --build -d
```

Первая сборка занимает несколько минут (устанавливаются зависимости Python и сборка React). При старте Backend автоматически применяет миграции Alembic (`alembic upgrade head` в команде контейнера) — вручную миграции запускать не нужно.

Проверка готовности:

```powershell
docker compose exec -T backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/ready').status)"
```

Состояние контейнеров:

```powershell
docker compose ps
```

Все пять сервисов должны быть `healthy`/`running`. Веб-интерфейс: **http://localhost:5173**.

## Шаг 4. Синтетический реестр ЕГЭ (ФИС ГИА)

Синтетическая ФИС ГИА — отдельная БД `mai_fis_gia` на том же PostgreSQL.
Базовая фикстура (участники `SYN-*` с баллами) создаётся **автоматически
при старте backend** (`python -m app.init_databases`, вызывается в
entrypoint до миграций): если реестр пуст — загружается `fixtures/synthetic_ege_registry.json`.

Для обновления или собственного файла в локальном профиле:

```bash
docker compose exec backend python -m app.synthetic_ege_registry /app/fixtures/synthetic_ege_registry.json
```

Команда пишет именно в БД `mai_fis_gia` (не в служебную). В локальной
разработке — из каталога `backend` с настроенным `DATABASE_URL`:

```bash
cd backend
python -m app.synthetic_ege_registry fixtures/synthetic_ege_registry.json
```

На внешнем стенде рабочее подключение ФИС доступно только для чтения. Загрузку выполняет владелец стенда с учётной записью инициализации.

В JSON анкеты находятся в массиве `candidates`, а баллы в массиве `results`. Агент находит тестовую запись по ФИО и дате рождения через MCP-инструмент `search_synthetic_ege_results`, листает реестр через `list_synthetic_ege_candidates` / `get_synthetic_ege_results` и переносит данные в собственную БД (`sql_query`). Чтобы применить исправление к ранее загруженным записям, добавьте к команде `--replace-conflicts`.

## Шаг 5. Проверка рабочего сценария

Короткий сценарий для подтверждения, что всё живое:

1. **Web**: открыть http://localhost:5173 — страница чата без регистрации (сессия создаётся автоматически). Написать вопрос — ответ приходит через Hermes (первый запрос на сессию может занять до минуты: запуск ACP-процесса). Отправить изображение — агент проанализирует его нативным vision.
2. **Источники данных**: попросить агента показать результаты ЕГЭ тестового участника (например, «Алексей Иванович Иванов», 14.03.2008) — ответ придёт из синтетической ФИС ГИА; попросить перенести данные участника в его собственную БД — агент прочтёт ФИС через MCP и запишет через `sql_query` (таблицы `applicants`/`ege_scores` в БД `mai_agent`).
3. **Telegram**: отправить боту `/start`, затем вопрос — ответ от того же агента. Команда `/new` начинает новый диалог с чистым контекстом (создаётся новая сессия Hermes, предыдущая история не переносится).
4. **Восстановление**: после `docker compose restart backend` история диалога восстанавливается — она хранится в хранилище Hermes (volume `hermes_state`), а не в памяти процесса.

## Обновление после изменений в репозитории

Получите актуальные исходники командой `git pull`. Для установки со старым томом `hermes_home` сначала остановите старый Backend. Совместите настройки внешнего профиля из [инструкции периметра](EXTERNAL_PERIMETER.md) с новой версией. Соберите образ Hermes без запуска контейнеров, затем перенесите историю и память в пустой `hermes_state` по [инструкции миграции](HERMES_EGRESS.md#перенос-данных-из-hermes_home). Подтвердите восстановление прежнего диалога на тестовой копии перед первым запуском с существующими привязками.

После подготовки локальный профиль запускается так:

```powershell
docker compose up --build -d
```

- Для внешнего профиля используйте команду с соответствующим override из [инструкции периметра](EXTERNAL_PERIMETER.md). Служебные роли и миграции настраивает `db-init`.
- Постоянный том `postgres_data` сохраняет данные при пересборке. Том `hermes_state` хранит историю и память.
- `index.html` отдаётся с `Cache-Control: no-cache`, ассеты хешируются Vite.

## Резервное копирование и восстановление

Копируйте `mai_backend`, `mai_agent`, `mai_fis_gia` и профиль Hermes отдельно
в закрытое хранилище вне репозитория. Порядок работы с копиями и проверка
восстановления на синтетических данных описаны в
[протоколе публикации и резервного копирования](ARTIFACT_PUBLICATION.md#резервные-копии).

## Устранение неполадок

| Симптом | Причина / решение |
|---|---|
| `port is already allocated` при `up` | Для локального чата задайте `MAI_WEB_PORT`. В профиле разработчика порты меняются через `MAI_DEV_POSTGRES_PORT` и `MAI_DEV_BACKEND_PORT`. |
| Backend в цикле перезапусков, в логах ошибка миграции | `docker logs mai-agent-backend-1` — обычно видна конкретная причина (например, конфликт ревизий). Миграции транзакционные, БД не повреждается. |
| Чат отвечает ошибкой про провайдера/модель | Не задан `LLM_API_KEY` в `.env` (после правки — `docker compose up -d hermes-egress`). Без ключа Hermes падает на дефолтный провайдер. |
| Ошибки TLS при вызовах LLM | Установить `AI_API_CA_BUNDLE=/app/certs/mai-api-ca-chain.pem` в `.env` и пересоздать `hermes-egress`. |
| Первый ответ чата очень долгий | Это нормальный запуск ACP-процесса (`ACP_STARTUP_TIMEOUT_SECONDS=180`); последующие ответы в сессии быстрее. |
| Telegram не отвечает | Проверить `TELEGRAM_BOT_TOKEN`; логи: `docker logs mai-agent-backend-1 \| findstr telegram` (Windows) / `grep telegram` (Linux). Polling только в Backend — параллельный polling из других клиентов дублирует сообщения. |
| Фронтенд «пустой»/старый JS | Жёсткая перезагрузка страницы (Ctrl+Shift+R). Нормально — только что после деплоя браузер мог держать старый `index.html` до обновления кэша. |
| Нужны логи Hermes | Проверьте журнал контейнера `hermes` и файлы журнала в его профиле. |

## Тесты на новой машине

Unit/API-тесты (нужен только Python, Docker не требуется — `tests/conftest.py` подставляет тестовую SQLite-БД):

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # Windows; в Linux/macOS: source .venv/bin/activate
pip install -e ".[test]"
python -m pytest ../tests -q
```

Сквозной E2E на Compose-стенде (20 проверок: сессии, контекст, MCP-инструменты,
штатные инструменты Hermes, изоляция сессий, Telegram-привязка; нужен только
Python со стандартной библиотекой):

```powershell
docker compose -f docker-compose.yml -f compose.dev.yml up -d
python scripts/e2e_minimal_agent.py
```

Скрипт создаёт собственные тестовые сессии (не удаляет их — при желании
они удаляются из `agent_sessions` вручную). Результат пишется в
`scripts/e2e_minimal_agent_result.json`.

## Чек-лист готовности нового ПК

- [ ] `docker compose ps` показывает запущенный frontend и статус healthy у backend и PostgreSQL.
- [ ] Проверка `/ready` изнутри контейнера backend вернула 200.
- [ ] http://localhost:5173 — открывается чат с агентом (без регистрации).
- [ ] Чат отвечает (задан `LLM_API_KEY`): Web и Telegram.
- [ ] Telegram-бот: `/new` начинает новый диалог.
- [ ] `python scripts/e2e_minimal_agent.py` — 20/20 PASS.
