# Базовый аудит логирования (Issue #5)

Дата проведения: 2026-11-29  
Статус: Завершено (фиксация исходного состояния «как есть» до доработок логирования)

## 1. Параметры тестового стенда

- **Commit SHA:** `e1c425e0e0d0014153de9c8bc419c2426bc049ec`
- **Модель LLM:** `deepseek-v4.1-flash` (`provider=custom`, `base_url=https://mai.ru`)
- **Конфигурация окружения (без секретов):**
  - Развёртывание: Docker Compose (`backend`, `frontend`, `postgres`)
  - `LLM_API_KEY`: `<REDACTED>` (задан)
  - `TELEGRAM_BOT_TOKEN`: `<REDACTED>` (задан, polling активен)
  - `AI_API_CA_BUNDLE`: `/app/certs/mai-api-ca-chain.pem`
  - Базы данных PostgreSQL: `mai_backend`, `mai_agent`, `mai_fis_gia` (инициализированы, загружен синтетический реестр ЕГЭ `synthetic_ege_registry.json`)
  - Уровень логирования по умолчанию: `INFO` (для `uvicorn`, `app.*`, `httpx`, `hermes`)

---

## 2. Карта источников журналов (проверенные и недоступные)

### Проверенные источники журналов

| Компонент | Источник / Контейнер | Механизм вывода | Что попадает в журнал |
| :--- | :--- | :--- | :--- |
| **Backend (FastAPI / Uvicorn)** | `backend-1` (`stdout` / `stderr`) | `docker compose logs backend` | HTTP-запросы (`method`, `path`, `status_code`, IP клиента), healthcheck `GET /ready`, события `alembic` |
| **Telegram Service** | `backend-1` (`stdout` / `stderr`) | Логгер `app.telegram_service` и `httpx` | Входящие апдейты (`update_id`, `chat_id`, полный текст сообщения), этапы обработки, полные URL-запросы `httpx` к `api.telegram.org` |
| **ACP (канал связи Backend ↔ Hermes)** | `backend-1` (`stdout` / `stderr`) и `/root/.hermes/logs/agent.log` | Логгер `app.hermes_client` и внутренний логгер Hermes | Открытие/загрузка сессий (`session_id`), контекст хода (`platform=acp`, `model`, `history`, `msg`), токены и латентность вызовов LLM |
| **ACP / Agent Errors** | `backend-1` (`/root/.hermes/logs/errors.log`) | Внутренний файловый логгер Hermes | Предупреждения `tools.registry` о недоступных инструментах, ошибки выполнения инструментов и сбои API |
| **MCP (FastMCP)** | `backend-1` (`stdout` / `stderr`) и `/root/.hermes/logs/agent.log` | Логгер `agent.tool_executor` (внутри Hermes) | Имя вызванного MCP-инструмента (`mcp__mai_agent__sql_query`), время выполнения, текст ошибки PostgreSQL и SQL-запрос при сбое |
| **Frontend** | `frontend-1` (`stdout` / `stderr`) | `docker compose logs frontend` | Системные события запуска и access/error логи `nginx/1.31.5` |
| **PostgreSQL** | `postgres-1` (`stdout` / `stderr`) | `docker compose logs postgres` | События инициализации кластера БД и системные сообщения СУБД |

### Недоступные / отсутствующие журналы
- **Централизованный агрегатор логов (Loki / ELK / OpenTelemetry):** отсутствует, журналы распределены между `stdout` Docker-контейнеров и локальными файлами внутри `backend-1`.
- **Внешнее хранилище логов Hermes:** файлы `/root/.hermes/logs/agent.log` и `errors.log` не смонтированы в Docker volume на хост и недоступны без прямого `docker compose exec`.
- **Отдельный HTTP/RPC-журнал MCP-сервера:** вызовы инструментов `mai_fis_gia` и `mai_agent` не логируются самим сервером FastMCP при успешном выполнении (видны только со стороны клиента Hermes при ошибках).
- **Журнал SQL-запросов на уровне PostgreSQL (`log_statement`):** в стандартной конфигурации `postgres-1` отключён.
---

## 3. Команды и инструкция для повторения

> **Правило безопасности:** сырые журналы контейнеров не сохраняются на диск без предварительного обезличивания, так как `httpx` в базовой сборке пишет в `stdout` URL запросов Telegram Bot API с открытым токеном. Фильтрация и маскирование выполняются в потоке до вывода.

1. Запустить стек и загрузить синтетический реестр ЕГЭ:
   ```bash
   docker compose up --build -d
   docker compose exec backend python -m app.synthetic_ege_registry /app/fixtures/synthetic_ege_registry.json
   ```
2. Выполнить контролируемые парные сценарии (штатный + отказ/сбой) с уникальными синтетическими метками (`AUDIT_*`):
   - **Backend:**
     - *Штатно (`AUDIT_BE_OK_01`):* создать сессию `POST /chat/sessions` и отправить валидный JSON `{"content": "AUDIT_BE_OK_01"}` на `POST /chat/sessions/{id}/messages` -> наблюдается HTTP `200 OK`.
     - *Ошибка валидации схемы (`AUDIT_BE_ERR_01`):* отправить JSON без обязательного поля `content` (`{"broken_AUDIT_BE_ERR_01": 123}`) на `POST /chat/sessions/{id}/messages` -> FastAPI отклоняет запрос до вызова Hermes, наблюдается HTTP `422 Unprocessable Entity`.
   - **Telegram (прогон выполняется в существующем чате с уже созданной записью `AgentSession`):**
     - *Штатно (`AUDIT_TG_OK_01`):* отправить текстовое сообщение `AUDIT_TG_OK_01` в существующий чат бота -> бот возвращает ответ агента.
     - *Контролируемый отказ (`AUDIT_TG_REJ_01`):* отправить в чат бота файл/документ (например, `AUDIT_TG_REJ_01.txt`) -> `TelegramService._handle_update` отклоняет вложение с ответом *«Пока поддерживаются только текст и изображения.»*, не передавая его в Hermes и не создавая отдельной записи в логе.
     - *Контролируемый сбой доставки (`AUDIT_TG_ERR_01`):* в существующем чате (где сессия уже инициализирована ранее) при недоступности процесса ACP (см. сценарий `AUDIT_ACP_ERR_01` ниже) отправить сообщение в Telegram -> вызов проходит `_ensure_session` и падает на этапе `prompt`, в логе `app.telegram_service` фиксируется `WARNING: Telegram hermes prompt failed after <sec>: Unable to start Hermes ACP`, а пользователю отправляется ответ *«Агент временно недоступен: Unable to start Hermes ACP»* (для нового чата без сессии сбой произошёл бы раньше в `_ensure_session` с текстом *«Агент временно недоступен: попробуйте позже.»*).
   - **ACP (канал связи Backend ↔ Hermes):**
     - *Штатно (`AUDIT_ACP_OK_01`):* отправить сообщение через Web или Telegram при штатной конфигурации -> `hermes_client` открывает/загружает сессию и получает ответ модели.
     - *Воспроизводимый сбой запуска (`AUDIT_ACP_ERR_01`):* временно задать в `.env` несуществующую команду запуска агента (`HERMES_COMMAND=nonexistent-hermes-acp`), перезапустить `backend` (`docker compose up -d backend`) и отправить валидный запрос в существующую сессию -> процесс subprocess `hermes-acp` не стартует, при обращении через Telegram фиксируется `WARNING app.telegram_service: Telegram hermes prompt failed after <sec>: Unable to start Hermes ACP`, а при обращении через Web API возвращается HTTP `503 Service Unavailable`. После проверки удалить тестовую строку из `.env` и перезапустить `backend`.
   - **MCP (инструменты `mai_fis_gia` и `mai_agent`):**
     - *Штатно (`AUDIT_MCP_OK_01`):* запросить через агента поиск в синтетическом реестре ЕГЭ по метке `AUDIT_MCP_OK_01` -> вызывается `search_synthetic_ege_results`.
     - *Ошибка (`AUDIT_MCP_ERR_01`):* запросить через агента выполнение SQL-запроса к несуществующей таблице `SELECT * FROM nonexistent_table_AUDIT_MCP_ERR_01` -> `sql_query` завершается ошибкой PostgreSQL `UndefinedTable`.
3. Проверить наличие меток и категорий полей в потоке журналов с обязательным маскированием секретов до вывода (без сохранения необработанных логов на диск):
   ```bash
   docker compose logs backend | sed -E 's/bot[0-9]+:[A-Za-z0-9_-]+/bot<REDACTED>/g; s/sk-[A-Za-z0-9_-]+/sk-<REDACTED>/g' | grep -E "AUDIT_|Telegram|hermes|sql_query|UndefinedTable|POST /chat"
   ```
   Для проверки внутренних файлов Hermes внутри контейнера (без копирования сырого файла на хост):
   ```bash
   docker compose exec backend grep -E "AUDIT_|tool_executor|conversation_loop" /root/.hermes/logs/agent.log | sed -E 's/bot[0-9]+:[A-Za-z0-9_-]+/bot<REDACTED>/g'
   ```

---

## 4. Протокол исходного прогона (таблица полей)

| Сценарий (ID метки) | Источник журнала | Тип поля (категория) | Присутствует или отсутствует |
| :--- | :--- | :--- | :--- |
| **Backend: штатный запрос** (`AUDIT_BE_OK_01`) | `backend-1` (`stdout` / `uvicorn`) | `client_ip`, `http_method`, `endpoint_path`, `session_id`, `http_status` (`200`) | **Присутствует** |
| **Backend: штатный запрос** (`AUDIT_BE_OK_01`) | `backend-1` (`stdout` / `uvicorn`) | `raw_request_body` (текст запроса с меткой) | **Отсутствует** |
| **Backend: ошибка валидации схемы** (`AUDIT_BE_ERR_01`) | `backend-1` (`stdout` / `uvicorn`) | `client_ip`, `http_method`, `endpoint_path`, `http_status` (`422`) | **Присутствует** |
| **Backend: ошибка валидации схемы** (`AUDIT_BE_ERR_01`) | `backend-1` (`stdout` / `uvicorn`) | `invalid_payload_body` (тело ошибочного запроса) | **Отсутствует** |
| **Telegram: штатный запрос** (`AUDIT_TG_OK_01`) | `backend-1` (`stdout` / `app.telegram_service`) | `timestamp`, `log_level`, `update_id`, `chat_id`, `raw_message_text` (метка зафиксирована в логе) | **Присутствует** |
| **Telegram: HTTP-поллинг** (`AUDIT_TG_OK_01`) | `backend-1` (`stdout` / `httpx`) | `http_method`, `api_url`, `bot_token` (в открытом виде в URL до маскирования) | **Присутствует** |
| **Telegram: отказ по типу вложения** (`AUDIT_TG_REJ_01`) | `backend-1` (`stdout` / `app.telegram_service`) | Запись в журнале об отклонении `document` (ветка возврата текста без вызова `logger`) | **Отсутствует** |
| **Telegram: сбой доставки ответа (существующий чат)** (`AUDIT_TG_ERR_01`) | `backend-1` (`stdout` / `app.telegram_service`) | `timestamp`, `log_level` (`WARNING`), `logger_name`, `duration_sec`, `error_summary` (`Telegram hermes prompt failed`) | **Присутствует** |
| **ACP: штатный ход агента** (`AUDIT_ACP_OK_01`) | `backend-1` (`/root/.hermes/logs/agent.log` + `stdout`) | `timestamp`, `session_id`, `model`, `provider`, `platform` (`acp`), `raw_user_msg`, `tokens`, `latency_sec` | **Присутствует** |
| **ACP: сбой запуска процесса** (`AUDIT_ACP_ERR_01`) | `backend-1` (`stdout` / `app.telegram_service` + `uvicorn`) | `timestamp`, `log_level` (`WARNING`), `logger_name`, `duration_sec`, `error_summary` (`Unable to start Hermes ACP`), `http_status` (`503`) | **Присутствует** |
| **MCP: штатный поиск ЕГЭ** (`AUDIT_MCP_OK_01`) | `backend-1` (`/root/.hermes/logs/agent.log`) | `timestamp`, `session_id`, `tool_turns`, `model_turn_metrics` | **Присутствует** |
| **MCP: штатный поиск ЕГЭ** (`AUDIT_MCP_OK_01`) | `backend-1` (`stdout` / сервер FastMCP) | `tool_name`, `tool_arguments` (ФИО, дата рождения, метка поиска), `tool_response` | **Отсутствует** |
| **MCP: ошибка SQL** (`AUDIT_MCP_ERR_01`) | `backend-1` (`stdout` + `/root/.hermes/logs/agent.log`) | `timestamp`, `log_level` (`WARNING`), `session_id`, `tool_name` (`mcp__mai_agent__sql_query`), `db_error_type` (`UndefinedTable`), `raw_sql_query` (метка зафиксирована в логе) | **Присутствует** |
