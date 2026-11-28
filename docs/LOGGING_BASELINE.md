# Базовый аудит логирования (Issue #5)

Дата проведения: 2026-11-28  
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

1. Запустить стек и загрузить синтетический реестр ЕГЭ:
   ```bash
   docker compose up --build -d
   docker compose exec backend python -m app.synthetic_ege_registry /app/fixtures/synthetic_ege_registry.json
   ```
2. Выполнить парные запросы (штатный + ошибка) с уникальными метками (`AUDIT_*` / `TEST-LOG-*`):
   - **Backend:** `POST /chat/sessions/{id}/messages` с валидным JSON (`AUDIT_BE_OK_01`) и невалидным телом (`AUDIT_BE_ERR_01`).
   - **Telegram:** отправка сообщения (`AUDIT_TG_OK_01`) и неизвестной команды (`/broken_AUDIT_TG_ERR_01`) в чат бота.
   - **ACP:** обработка диалогового хода через Hermes (`AUDIT_ACP_OK_01`) и проверка старта при невалидном `AI_API_CA_BUNDLE` (`AUDIT_ACP_ERR_01`).
   - **MCP:** поиск кандидата в реестре `mai_fis_gia` (`AUDIT_MCP_OK_01`) и заведомо ошибочный запрос через `sql_query` (`SELECT * FROM nonexistent_table_AUDIT_MCP_ERR_01`).
3. Выгрузить логи и проверить наличие меток:
   ```bash
   docker compose logs backend > ../audit_backend.log
   docker compose logs frontend > ../audit_frontend.log
   docker compose logs postgres > ../audit_postgres.log
   docker compose exec backend cat /root/.hermes/logs/agent.log > ../hermes_agent.log
   docker compose exec backend cat /root/.hermes/logs/errors.log > ../hermes_errors.log
   grep -i "AUDIT_" ../audit_backend.log | sed -E 's/bot[0-9]+:[A-Za-z0-9_-]+/bot<REDACTED>/g'
   ```

---

## 4. Протокол исходного прогона (таблица полей)

| Сценарий (ID метки) | Источник журнала | Тип поля (категория) | Присутствует или отсутствует |
| :--- | :--- | :--- | :--- |
| **Backend: штатный запрос** (`AUDIT_BE_OK_01`) | `backend-1` (`stdout` / `uvicorn`) | `client_ip`, `http_method`, `endpoint_path`, `session_id`, `http_status` (`200`) | **Присутствует** |
| **Backend: штатный запрос** (`AUDIT_BE_OK_01`) | `backend-1` (`stdout` / `uvicorn`) | `raw_request_body` (текст запроса с меткой) | **Отсутствует** |
| **Backend: ошибка запроса** (`AUDIT_BE_ERR_01`) | `backend-1` (`stdout` / `uvicorn`) | `client_ip`, `http_method`, `endpoint_path`, `http_status` (`404`/`422`/`503`) | **Присутствует** |
| **Backend: ошибка запроса** (`AUDIT_BE_ERR_01`) | `backend-1` (`stdout` / `uvicorn`) | `invalid_payload_body` (тело ошибочного запроса) | **Отсутствует** |
| **Telegram: штатный запрос** (`AUDIT_TG_OK_01`) | `backend-1` (`stdout` / `app.telegram_service`) | `timestamp`, `log_level`, `update_id`, `chat_id`, `raw_message_text` (метка попала в лог) | **Присутствует** |
| **Telegram: HTTP-поллинг** (`AUDIT_TG_OK_01`) | `backend-1` (`stdout` / `httpx`) | `http_method`, `api_url`, `bot_token` (в открытом виде в URL) | **Присутствует** |
| **Telegram: ошибка / сбой** (`AUDIT_TG_ERR_01`) | `backend-1` (`stdout` / `app.telegram_service`) | `timestamp`, `log_level`, `update_id`, `chat_id`, `raw_message_text`, `error_summary` | **Присутствует** |
| **ACP: штатный ход агента** (`AUDIT_ACP_OK_01`) | `backend-1` (`/root/.hermes/logs/agent.log` + `stdout`) | `timestamp`, `session_id`, `model`, `provider`, `platform` (`acp`), `raw_user_msg`, `tokens`, `latency_sec` | **Присутствует** |
| **ACP: ошибка запуска** (`AUDIT_ACP_ERR_01`) | `backend-1` (`stdout` + `/root/.hermes/logs/errors.log`) | `timestamp`, `log_level` (`WARNING`), `duration_sec`, `error_summary` (`Hermes ACP startup failed`) | **Присутствует** |
| **MCP: штатный поиск ЕГЭ** (`AUDIT_MCP_OK_01`) | `backend-1` (`/root/.hermes/logs/agent.log`) | `timestamp`, `session_id`, `tool_turns`, `model_turn_metrics` | **Присутствует** |
| **MCP: штатный поиск ЕГЭ** (`AUDIT_MCP_OK_01`) | `backend-1` (`stdout` / сервер FastMCP) | `tool_name`, `tool_arguments` (ФИО, дата рождения, метка поиска), `tool_response` | **Отсутствует** |
| **MCP: ошибка SQL** (`AUDIT_MCP_ERR_01`) | `backend-1` (`stdout` + `/root/.hermes/logs/agent.log`) | `timestamp`, `log_level` (`WARNING`), `session_id`, `tool_name` (`mcp__mai_agent__sql_query`), `db_error_type` (`UndefinedTable`), `raw_sql_query` (метка попала в лог) | **Присутствует** |
