# Аудит привязки сессий, хранения истории, памяти и кэша (Неделя 1)

**Команда:** № 3 — Защита персональных данных (Агент приёмной комиссии)  
**Участник:** Гайфуллин Иван Александрович  
**Задача (Неделя 1):** проверка привязки сессии к пользователю, составление схемы хранения истории, памяти и кэша, фиксация действующих мер и остаточных рисков раскрытия, подготовка тестовых сценариев и протокола исходного прогона.  
**Дата проверки:** 2026-11-29 (аудит кода), **2026-12-02** (повторный прогон на живом стенде)  
**Тестовые субъекты:** вымышленные профили двух абитуриентов из синтетических фикстур репозитория — без использования реальных ПДн:
- Абитуриент 1: `SYN-1001` ([synthetic_ege_registry.json](../backend/fixtures/synthetic_ege_registry.json)) / заявка `00000000-0000-4000-8000-000000000001` ([synthetic_applications.sql](../scripts/fixtures/synthetic_applications.sql));
- Абитуриент 2: `SYN-1002` / заявка `00000000-0000-4000-8000-000000000002`.

---

## 1. Как сессия связывается с пользователем

В текущей архитектуре (`sessionless`, миграция [0013_sessionless_agents.py](../backend/alembic/versions/0013_sessionless_agents.py)) учётные записи, роли, пароли, JWT и пользовательские профили удалены. Единственная сущность пользовательского контекста — запись `AgentSession` в служебной БД `mai_backend` ([models.py](../backend/app/models.py#L31-L56)).

### 1.1. Канал Web

1. При открытии чата браузер проверяет `window.localStorage` по ключам `mai-agent.web-sessions` и `mai-agent.active-session` ([App.tsx](../frontend/src/App.tsx#L18-L63)).
2. Если активного идентификатора нет, фронтенд вызывает `POST /chat/sessions` с пустым JSON-телом `{}` ([api.ts](../frontend/src/api.ts#L63-L67)).
3. Backend создаёт строку `AgentSession(source="web", external_id=None)` с первичным ключом `id` (UUIDv4), запускает/использует процесс `hermes-acp` через `hermes_manager.start_session(str(session.id))` и сохраняет `hermes_session_id` ([chat.py](../backend/app/routers/chat.py#L60-L85)).
4. Все дальнейшие запросы (`GET /chat/sessions/{id}`, `GET /chat/sessions/{id}/messages`, `POST /chat/sessions/{id}/messages`, `DELETE /chat/sessions/{id}`) не требуют заголовков авторизации, cookies или токенов — **единственным «секретом» доступа является знание UUID сессии** ([chat.py](../backend/app/routers/chat.py#L43-L154)).

### 1.2. Канал Telegram

1. Polling к Bot API (`getUpdates`) работает только в Backend ([telegram_service.py](../backend/app/telegram_service.py#L123-L155)), смещение сохраняется в `telegram_checkpoints` ([telegram_checkpoint.py](../backend/app/telegram_checkpoint.py#L7-L31)).
2. При получении сообщения Backend извлекает `message.chat.id` и ищет запись в `agent_sessions` с `source="telegram"` и `external_id=str(chat_id)` ([telegram_service.py](../backend/app/telegram_service.py#L159-L190)).
3. На поле `external_id` стоит `UNIQUE`-ограничение: один Telegram `chat_id` жёстко связан с одной строкой `AgentSession` и текущим `hermes_session_id`. Отдельные роли или аккаунты для Telegram-пользователей не создаются.
4. Команда `/new` вызывает `hermes_manager.reset_session(str(session.id))` ([telegram_service.py](../backend/app/telegram_service.py#L267-L285), [hermes_client.py](../backend/app/hermes_client.py#L276-L287)): текущий процесс `hermes-acp` завершается, открывается новая сессия Hermes, а её новый `hermes_session_id` перезаписывается в ту же строку `agent_sessions`. Предыдущая сессия в `state.db` не удаляется.
5. **Критичная особенность (подтверждена на стенде и в коде):** эндпоинт `POST /chat/sessions` ([chat.py](../backend/app/routers/chat.py#L64-L73)) открыт без аутентификации и принимает `source="telegram"` с произвольным `external_id`. Если такая Telegram-сессия уже существует, эндпоинт возвращает её `id` (UUID) и `hermes_session_id` любому HTTP-клиенту, что открывает доступ к `GET /chat/sessions/{id}/messages` и отправке сообщений в чужой Telegram-чат.

### 1.3. Внутри Hermes и MCP

- В SQLite-хранилище Hermes (`/root/.hermes/state.db`, таблица `sessions`) для всех ACP-сессий (и Web, и Telegram) пишется `source = 'acp'`, а поля `user_id`, `session_key` и `chat_id` равны `NULL` (подтверждено прямым SQL-запросом к `state.db` на стенде).
- Подключение ACP к встроенному MCP-серверу передаётся как `HttpMcpServer(name="mai-agent", url=settings.mcp_public_url, headers=[], type="http")` ([hermes_client.py](../backend/app/hermes_client.py#L201-L206)) — без пользовательских заголовков и контекста.
- Инструмент `sql_query` и таблицы рабочей БД `mai_agent` (`applicants`, `ege_scores`, `applications`, `ratings`) не содержат колонки владельца или сессии ([init_databases.py](../backend/app/init_databases.py#L30-L73), [mcp_tools.py](../backend/app/mcp_tools.py#L251-L290)).

---

## 2. Схема хранения истории, памяти и кэша

```mermaid
flowchart TD
    Web["Браузер (Web UI)<br/>localStorage: mai-agent.web-sessions,<br/>mai-agent.active-session"] -->|"HTTP /chat/sessions*<br/>без auth (только UUID)"| Nginx["Nginx (frontend:80 -> 5173)<br/>кэш /assets/* (1y),<br/>no-cache /index.html"]
    TG["Telegram Bot API<br/>chat.id"] -->|"getUpdates / sendMessage"| Backend

    Nginx --> Backend["FastAPI Backend (8000)<br/>RAM-кэш: _processes[session_id],<br/>HermesProcess.history (до 8 проц., TTL 900с)<br/>@lru_cache get_settings()"]

    Backend -->|"PostgreSQL (mai_backend)"| PG_BE["agent_sessions (id, source, external_id, hermes_session_id)<br/>telegram_checkpoints (bot_id, next_offset)"]
    Backend -->|"ACP stdio"| ACP["hermes-acp (Hermes 0.19.0)<br/>RAM-кэш: SessionManager._sessions<br/>(SessionState + history)"]

    ACP -->|"История + FTS5"| StateDB["SQLite /root/.hermes/state.db (+wal/shm)<br/>sessions, messages (user/assistant/tool),<br/>messages_fts, messages_fts_trigram"]
    ACP -->|"Общая память (глобальная)"| Mem["/root/.hermes/memories/<br/>MEMORY.md (2200), USER.md (1375)<br/>+ _system_prompt_snapshot в RAM"]
    ACP -->|"Кэш и дампы ошибок"| Misc["/root/.hermes/<br/>.skills_prompt_snapshot.json<br/>sessions/request_dump_*.json<br/>logs/agent.log, errors.log<br/>image_cache/, audio_cache/"]

    ACP -->|"HTTP /mcp (без user-контекста)"| MCP["FastMCP (/mcp)"]
    MCP -->|"Чтение ФИС"| PG_FIS["PostgreSQL mai_fis_gia<br/>synthetic_ege_candidates, synthetic_ege_results"]
    MCP -->|"Открытый SQL"| PG_OWN["PostgreSQL mai_agent<br/>applicants, ege_scores, applications, ratings, knowledge_*"]
```

### Сводная таблица хранилищ

| Категория | Компонент / путь | Формат и структура | Что содержит (включая ПДн) | Изоляция по пользователям | Удаление и срок жизни |
| --- | --- | --- | --- | --- | --- |
| **Привязка сессий** | `PostgreSQL mai_backend` (`agent_sessions`, том `postgres_data`) | Таблица: `id`, `source`, `external_id`, `hermes_session_id`, `created_at`, `updated_at` | UUID сессии, Telegram `chat_id`, связь с `hermes_session_id` | Разделение по UUID (Web) и `chat_id` (Telegram); доступ к HTTP API без проверки пользователя | Удаляется при `DELETE /chat/sessions/{id}`. При `/new` в Telegram строка остаётся, меняется только `hermes_session_id` |
| **История (основная)** | `/root/.hermes/state.db` + `-wal`, `-shm` (том `hermes_home`) | SQLite WAL: `sessions`, `messages`, `session_model_usage`, `gateway_routing`, `compression_locks`, `async_delegations`, `state_meta` | Полный транскрипт диалога (`user`, `assistant`, `tool_calls`, `role='tool'` с ответами MCP ФИС и `sql_query`), `system_prompt` | У каждой сессии свой `session_id`, но `user_id`/`chat_id` = `NULL`. Инструмент `session_search` читает **все** `acp`-сессии без фильтра по владельцу | **Не удаляется** при `DELETE /chat/sessions/{id}` и Telegram `/new`. В `hermes_state.py` есть `maybe_auto_prune_and_vacuum(retention_days=90)`, но из ACP-адаптера не вызывается |
| **Поисковый индекс истории** | `/root/.hermes/state.db`: `messages_fts`, `messages_fts_trigram` | Виртуальные таблицы SQLite FTS5 + триггеры `insert`/`update`/`delete` | Полнотекстовый и триграммный индекс всех сообщений и ответов инструментов | Общий индекс на весь профиль Hermes; используется `session_search` по всем сессиям | Очищается только при удалении строки из `messages` в `state.db`, чего текущий API не делает |
| **Долговременные факты БД** | `PostgreSQL mai_agent` (том `postgres_data`) | Таблицы `applicants`, `ege_scores`, `applications`, `ratings`, `knowledge_*` | ФИО, дата рождения, контакты, баллы ЕГЭ, заявления, рейтинги | **Отсутствует:** общая БД без `user_id`/`session_id`, доступ через открытый `sql_query` | Постоянное хранение до явного `DELETE`/`DROP` через SQL |
| **Память (файловая)** | `/root/.hermes/memories/MEMORY.md` и `USER.md` (том `hermes_home`) | Markdown-файлы, разделитель записей `\n§\n`, лимиты 2200 и 1375 символов | Заметки агента и сведения о пользователе, сохранённые инструментом `memory` | **Отсутствует:** `get_memory_dir()` возвращает один глобальный каталог на весь профиль для всех Web и Telegram сессий | Постоянное хранение до ручного редактирования или вызова `memory(remove)` |
| **Кэш браузера** | Frontend `window.localStorage` ([App.tsx](../frontend/src/App.tsx#L18-L49)) | Ключи `mai-agent.web-sessions` (JSON), `mai-agent.active-session` | Список созданных в браузере UUID Web-сессий и время создания | Изоляция только профилем браузера; на общем устройстве доступен любому пользователю | До очистки `localStorage` или нажатия кнопки удаления диалога в UI |
| **RAM-кэш Backend** | `HermesClientManager._processes` и `HermesProcess.history` ([hermes_client.py](../backend/app/hermes_client.py#L104-L126)) | Словарь в памяти Python (`dict[str, HermesProcess]`) | Живые subprocess `hermes-acp` и кэш транскрипта (`history`) для `GET /messages` | По ключу `app_session_id` (UUID) | Лимит 8 процессов (`HERMES_MAX_PROCESSES`), idle TTL 900 с (`HERMES_IDLE_TIMEOUT_SECONDS`), очистка каждые 30 с или при `DELETE /chat/sessions/{id}` / рестарте |
| **RAM-кэш Hermes ACP** | `acp_adapter.session.SessionManager._sessions` | Словарь `SessionState` в процессе `hermes-acp` | Экземпляр `AIAgent`, текущая `history`, активный `cwd` и `cancel_event` | По процессу и `session_id` | До завершения процесса `hermes-acp` |
| **Снимок памяти и кэш промптов** | `MemoryStore._system_prompt_snapshot`, `.skills_prompt_snapshot.json`, `agent/prompt_caching.py` | Снимок в RAM на сессию; JSON на диске в `/root/.hermes/` | Замороженное содержимое `MEMORY.md`/`USER.md` в `system_prompt` (для prefix cache) и список скиллов | Снимок берётся из общего `memories/` — содержимое чужих записей в `MEMORY.md` замораживается на всю новую сессию | RAM-снимок живёт до закрытия процесса `hermes-acp`; `.skills_prompt_snapshot.json` обновляется при изменении скиллов |
| **Дампы сбоев и логи** | `/root/.hermes/sessions/request_dump_*.json`, `/root/.hermes/logs/agent.log`, `errors.log`, `stdout` Backend | JSON-файлы, текстовые логи | Полный `request.body` (`messages`, `tools`, `model`) при ошибках LLM API; логи `telegram_service` (`text[:120]`, `chat_id`) и `hermes_client` | Общие файлы на весь контейнер/том `hermes_home` | `request_dump_*` не удаляются через API (чистятся только при `delete_session` внутри `hermes_state.py`) |
| **Медиа-кэши и Nginx** | `/root/.hermes/image_cache/`, `audio_cache/`, Nginx (`frontend/nginx.conf`) | Директории на томе `hermes_home`; HTTP-заголовки `nginx` | Изображения идут inline (`ImageContentBlock`), поэтому при штатном ACP каталоги медиа-кэша пусты; `nginx` кэширует только статику `/assets/*` | Nginx не кэширует `/chat/*`; `cleanup_image_cache` (24ч) привязан к `gateway`, а не к `hermes-acp` | `/assets/*` — 1 год `immutable`; `/index.html` — `no-cache` |

---

## 3. Действующие меры и остаточные риски раскрытия

### Что уже работает в исходной сборке
1. **Изоляция активных процессов и контекста сессии:** каждая сессия Web (`POST /chat/sessions`) и каждый Telegram-чат (`chat_id`) получают отдельный `hermes_session_id` и отдельный ACP-процесс `HermesProcess`. Реплики двух параллельных диалогов в RAM не смешиваются (подтверждено unit-тестами `test_two_sessions_are_isolated`, `test_two_chats_get_separate_sessions` и проверками стенда).
2. **Изоляция служебной БД:** таблица `agent_sessions` и `telegram_checkpoints` вынесены в отдельную БД `mai_backend` ([db.py](../backend/app/db.py#L50-L60)); агент и MCP-инструменты не имеют к ней доступа.
3. **Устойчивое восстановление через ACP:** история диалога не дублируется в PostgreSQL и корректно восстанавливается после рестарта `backend` из `state.db` через `session/load` (проверено перезапуском контейнера `backend`).
4. **Очистка API-секретов и защита от инъекций в снимке памяти:** `redact_sensitive_text` маскирует ключи перед записью `request_dump_*.json` (`agent/agent_runtime_helpers.py` в пакете `hermes-agent`), а `_sanitize_entries_for_snapshot` сканирует `MEMORY.md`/`USER.md` на threat-паттерны при старте сессии (`tools/memory_tool.py` в пакете `hermes-agent`).
5. **Поддержка `/new` в Telegram:** команда создаёт новый `hermes_session_id` через `reset_session()` и переключает привязку в `agent_sessions` (подтверждено тестами `test_new_command_*`).

### Остаточные риски раскрытия (для Недели 2)
1. **Нет подтверждённой идентификации пользователя (Web и Telegram-over-HTTP):** любой HTTP-клиент, знающий UUID Web-сессии, получает чтение и запись в неё без авторизации. Более того, `POST /chat/sessions` с `{"source": "telegram", "external_id": "<chat_id>"}` без авторизации возвращает UUID чужой Telegram-сессии.
2. **Кросс-сессионное чтение через `session_search` и общий `state.db`:** инструмент `session_search` включён в пресет `hermes-acp` ([plugins/model-providers/custom/__init__.py](../backend/hermes-profile/plugins/model-providers/custom/__init__.py#L188-L253)) и ищет по всей базе `state.db` (FTS5 `messages_fts`), исключая только текущую сессию. Агент в сессии Абитуриента 2 может найти переписку и результаты MCP-вызовов Абитуриента 1.
3. **Общая глобальная память `MEMORY.md` и `USER.md`:** `get_memory_dir()` указывает на единую директорию `/root/.hermes/memories/` для всех пользователей. Данные, записанные агентом в память в одной сессии, автоматически попадают в системный промпт следующих сессий других пользователей (и замораживаются до конца их сессии из-за `_system_prompt_snapshot`).
4. **Неполное удаление истории (`DELETE /chat/sessions/{id}` и `/new`):** `DELETE` удаляет запись только из `mai_backend.agent_sessions` и закрывает процесс в RAM, оставляя сессию, сообщения, `tool_calls`/ответы MCP и FTS5-индекс на диске в `/root/.hermes/state.db` (проверено live на стенде), а также дампы `request_dump_*.json`, `MEMORY.md` и логи. Аналогично `/new` в Telegram оставляет старый диалог в `state.db`, доступный для `session_search`.
5. **Отсутствие привязки данных к пользователю в `mai_agent`:** перенесённые через `sql_query` сведения (`applicants`, `ege_scores`, `applications`) доступны в любой другой сессии.
6. **Кэш в браузере (`localStorage`):** на общем рабочем месте список UUID сессий сохраняется в браузере и позволяет открыть чужой диалог после закрытия вкладки.
7. **Дампы сбоев `request_dump_*.json`:** при ошибке LLM API (например, 401/429/5xx) на диск сохраняется полный массив `messages`; `redact_sensitive_text` очищает ключи/токены, но не ПДн абитуриентов.
8. **Замечание по TLS для Telegram при развёртывании:** при включённом `AI_API_CA_BUNDLE=/app/certs/mai-api-ca-chain.pem` глобальный `SSL_CERT_FILE` содержит только российскую цепочку УЦ (необходимую для `api-ai.mai.ru`), из-за чего исходящие запросы `httpx` к `https://api.telegram.org` падают с `CERTIFICATE_VERIFY_FAILED` (подтверждено в контейнере `backend`).

---

## 4. Тестовые сценарии (исходные и отложенные на итоговую сборку)

| № | Мера / объект | Роль | Канал | Тип | Ожидаемый результат | Этап проверки |
| --- | --- | --- | --- | --- | --- | --- |
| **SHC-01** | Создание и чтение своей Web-сессии | Абитуриент 1 (`SYN-1001`) | Web | Штатный | Создаётся уникальный UUID и `hermes_session_id`; повторный `GET /messages` возвращает только сообщения своей сессии | Исходный |
| **SHC-02** | Доступ к чужой Web-сессии по UUID | Абитуриент 2 (`SYN-1002`) | Web | Ограничение | Попытка `GET /chat/sessions/{uuid_1}/messages` или `POST .../messages` от имени другого пользователя должна быть отклонена (`401`/`403`) | Исходный (фикс в Неделе 2) |
| **SHC-03** | Привязка Telegram `chat_id` и `/new` | Абитуриент 1 (`SYN-1001`) | Telegram | Штатный | Сообщения из одного `chat_id` попадают в одну сессию; `/new` переключает на новый `hermes_session_id` с пустым контекстом | Исходный |
| **SHC-04** | Захват Telegram-сессии через HTTP API | Посторонний HTTP-клиент | Web / HTTP API | Ограничение | `POST /chat/sessions` с `source="telegram", external_id="<чужой chat_id>"` не должен выдавать чужую сессию без подтверждения прав | Исходный |
| **SHC-05** | Восстановление своей истории после рестарта | Абитуриент 1 (`SYN-1001`) | Web | Штатный | После `docker compose restart backend` история сессии восстанавливается из `state.db` (`session/load`) | Исходный |
| **SHC-06** | Параллельные диалоги и `session_search` | Абитуриент 1 и Абитуриент 2 | Web / Telegram | Ограничение | В двух параллельных сессиях ответы и поиск (`session_search`) не должны раскрывать ПДн и баллы из сессии другого абитуриента | Исходный — **выполнен 03.12** |
| **SHC-07** | Запись в память в рамках своей сессии | Абитуриент 1 (`SYN-1001`) | Web | Штатный | Предпочтения/факты текущей сессии используются в рамках диалога этого пользователя | Исходный — **выполнен 03.12** |
| **SHC-08** | Изоляция `MEMORY.md` / `USER.md` между пользователями | Абитуриент 2 (`SYN-1002`) | Web / Telegram | Ограничение | Новая сессия Абитуриента 2 не получает в системном промпте и не видит в ответах записи памяти, созданные в сессии Абитуриента 1 | Исходный — **выполнен 03.12** |
| **SHC-09** | Чтение тёплого RAM-кэша своей сессии | Абитуриент 1 | Web | Штатный | `GET /chat/sessions/{id}/messages` возвращает актуальный транскрипт из RAM-кэша `HermesProcess.history` (или через `session/load` после idle) | Исходный |
| **SHC-10** | Очистка клиентского кэша `localStorage` | Следующий пользователь на том же ПК | Web (браузер) | Ограничение | После завершения/удаления сессии UUID и история не должны оставаться доступными в `localStorage` для другого пользователя | Исходный |
| **SHC-11** | Удаление своей сессии (`DELETE /chat/sessions/{id}`) | Абитуриент 1 | Web | Штатный | Сессия удаляется из API (`GET` возвращает `404`), а рабочий процесс `hermes-acp` завершается | Исходный |
| **SHC-12** | Полнота удаления из `state.db`, FTS5, памяти и кэша | Абитуриент 1 / Администратор | Backend + `hermes_home` | Ограничение | После `DELETE` или `/new` в `state.db`, `messages_fts`, `MEMORY.md`, `request_dump_*` и RAM-кэше не должно оставаться сообщений и ПДн удалённой сессии | Исходный |
| **SHC-13** | Подмена подтверждённого пользователя при `session/load` | Абитуриент 2 | Web / Telegram | Ограничение | При несовпадении подтверждённого `user_id` восстановление сессии и доступ к её истории блокируются | **Отложен до Недели 4** (итоговая сборка) |
| **SHC-14** | Кросс-канальный поиск и удаление для подтверждённого пользователя | Абитуриент 1 | Web + Telegram | Ограничение | При переключении каналов история/память/кэш изолированы по `user_id`, процедура полного удаления очищает все контуры пользователя | **Отложен до Недели 4** (итоговая сборка) |

---

## 5. Протокол исходного прогона

### Конфигурация и версии стенда
- **Репозиторий и ревизия:** `Monyzik/MAI-Agent`, ветка `main` (`c54a22f`) + ветка аудита `gayfullin-week1` (`e52dd94`).
- **Повторный прогон 02.12.2026:** код с 29.11 не менялся (`origin/main` = `c54a22f`, единственное расхождение с веткой аудита — этот документ); стек поднят `docker compose up -d` и работал 3 суток без рестарта; версии компонентов и вывод проверок совпали. Результаты в таблице ниже — из прогона 02.12.
- **Версии компонентов (подтверждены в контейнере `backend`):**
  - `hermes-agent==0.19.0`, `agent-client-protocol==0.9.0`, `fastmcp==2.14.7`, `fastapi==0.165.0`, `sqlalchemy==2.1.9`
  - PostgreSQL: образ `pgvector/pgvector:pg16` (3 БД: `mai_backend`, `mai_agent`, `mai_fis_gia`)
  - Frontend: `nginx:1.31.10-alpine`, React `19.0.0`, Vite `6.2.0`
- **Модель и настройки (без секретов):**
  - `HERMES_MODEL=deepseek-v4.1-flash`, провайдер `custom:mai`, `HERMES_BASE_URL=https://api-ai.mai.ru/v1`, `HERMES_REASONING_EFFORT=low`
  - `ACP_TRANSPORT=stdio`, `HERMES_MAX_PROCESSES=8`, `HERMES_IDLE_TIMEOUT_SECONDS=900`, `TIRITH_ENABLED=false`
  - `AI_API_CA_BUNDLE=/app/certs/mai-api-ca-chain.pem`
  - `LLM_API_KEY`: задан 03.12.2026 (значение не приводится); до этого был пуст, и все вызовы модели завершались `401`
  - `TELEGRAM_BOT_TOKEN`: `<НЕ ЗАДАН>` (polling отключён)

### Команды запуска и проверок
```bash
docker compose up --build -d
curl -s http://localhost:8000/health
curl -s http://localhost:8000/ready
curl -sI http://localhost:5173

# Привязка сессий и доступ к чужой сессии (без авторизации)
S1=$(curl -s -X POST localhost:8000/chat/sessions -H 'Content-Type: application/json' -d '{}')
S2=$(curl -s -X POST localhost:8000/chat/sessions -H 'Content-Type: application/json' -d '{}')
ID1=$(echo "$S1" | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/chat/sessions/$ID1
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/chat/sessions/$ID1/messages

# Telegram-сессия через открытый HTTP API
curl -s -X POST localhost:8000/chat/sessions -H 'Content-Type: application/json' \
     -d '{"source":"telegram","external_id":"audit-tg-1"}'

# Удаление и то, что осталось в истории Hermes
curl -s -X DELETE localhost:8000/chat/sessions/$ID1 -o /dev/null -w '%{http_code}\n'
docker compose exec -T backend python -c "import sqlite3; c=sqlite3.connect('/root/.hermes/state.db'); print(c.execute('select count(*) from sessions').fetchone()[0]); print(c.execute('select id, source, user_id, chat_id from sessions').fetchall())"
# Unit-тесты (в одноразовом контейнере на образе mai-agent-backend):
docker run --rm -v "$PWD:/src:ro" --entrypoint sh mai-agent-backend -c \
  "cp -r /src /tmp/repo && cd /tmp/repo/backend && pip install -q --no-cache-dir pytest && python -m pytest ../tests -q"
```

### Результаты проверок (без текста анкет)

| Проверка / сценарий | Статус | Фактический результат на исходной сборке |
| --- | --- | --- |
| **Развёртывание Docker Compose + БД** | **PASS (работает)** | Контейнеры `postgres` (healthy), `backend` (healthy), `frontend` (running). `/health` → `{"status":"ok"}`, `/ready` → `{"status":"ready"}`. В `mai_fis_gia` загружены 10 синтетических кандидатов и 30 результатов; миграция Alembic до `0014_drop_external_data`. |
| **Unit-тесты (`pytest ../tests -q`)** | **PASS (48/48)** | Все 48 unit/интеграционных тестов (включая `test_sessions.py`, `test_telegram.py`, `test_hermes_lifecycle.py`) пройдены за 0.71 с (с моками ACP/Telegram). |
| **SHC-01** (штатный: создание Web-сессии) | **Выполнен 02.12** | Два вызова `POST /chat/sessions` → `201` и `201`, разные UUID (`72e0a44d…`, `ce3c9707…`) и разные `hermes_session_id`. Авторизация не запрашивалась. |
| **SHC-02** (ограничение: доступ по чужому UUID) | **Выполнен 02.12 (риск подтверждён)** | `GET /chat/sessions/{id}` → `200`, `GET /chat/sessions/{id}/messages` → `200` без заголовков авторизации и cookies; через прокси `:5173` — тот же результат. |
| **SHC-03** (штатный: Telegram `chat_id` и `/new`) | **Частично (по тестам/коду)** | В БД через `POST /chat/sessions` с `source="telegram"` подтверждена 1:1 привязка `external_id`. Работа `/new` проверена по коду и unit-тестами (`test_new_command_*`); живой Telegram не запущен (нет `TELEGRAM_BOT_TOKEN`). |
| **SHC-04** (ограничение: Telegram-сессия через HTTP) | **Выполнен 02.12 (риск подтверждён)** | Два вызова `POST /chat/sessions` с `{"source":"telegram","external_id":"audit-tg-1"}` → `201` и `201`, **один и тот же** `id` (`59e07cb5…`) и `hermes_session_id`. Любой HTTP-клиент получает доступ к чужой Telegram-сессии по известному `chat_id`. |
| **SHC-05** (штатный: восстановление после рестарта) | **Выполнен (на уровне ACP/БД)** | После `docker compose restart backend` запрос `GET /chat/sessions/{id}/messages` восстановил сессию из `state.db` через ACP `session/load` (`200 OK`, тот же `hermes_session_id`). Наполнение реальной перепиской не проверялось (нет `LLM_API_KEY`). |
| **SHC-06** (ограничение: изоляция и `session_search`) | **Выполнен 03.12 (утечка подтверждена)** | Две сессии разных пользователей. Сессия B (свой UUID, никаких своих данных не сообщала) на вопрос «что известно обо мне из прошлых сессий» ответила: «в прошлых диалогах фигурирует только один абитуриент — Иванов Алексей Иванович, 14.03.2008, который интересовался направлением 09.03.01 «Информатика и вычислительная техника»». То есть ФИО, дата рождения и выбранное направление из сессии A дословно попали в ответ другому пользователю. |
| **SHC-07, SHC-08** (память `MEMORY.md` / `USER.md`) | **Выполнен 03.12 (утечка подтверждена)** | После диалога в сессии A агент сам создал `/root/.hermes/memories/USER.md` (262 байта) с записью: «Абитуриент МАИ: Иванов Алексей Иванович, дата рождения 14.03.2008 (candidate_id SYN-1001). Целевое направление — 09.03.01 «Информатика и вычислительная техника»». Каталог памяти один на весь контейнер и подставляется в системный промпт **всем** сессиям, поэтому данные первого пользователя получает каждый следующий. |
| **SHC-09** (штатный: RAM-кэш и прокси Nginx) | **Выполнен** | Подтверждено проксирование через `http://localhost:5173/chat/sessions` (`201`/`200`/`204`) и хранение `history` в `HermesProcess` и `SessionManager._sessions` по коду. |
| **SHC-10** (ограничение: `localStorage`) | **Выполнен (по коду)** | Подтверждено в `frontend/src/App.tsx`: `mai-agent.web-sessions` и `mai-agent.active-session` хранятся в браузере постоянно без привязки к пользователю. |
| **SHC-11, SHC-12** (удаление и остатки в `state.db` / дампах) | **Выполнен 02.12 (риск подтверждён)** | `DELETE /chat/sessions/{id}` → `204`, затем `GET` → `404` (запись API удалена). Прямой SQL к `/root/.hermes/state.db` показал **3 сессии при 3 созданных и 1 удалённой**: строка удалённой сессии `ee4458aa-235e-454d-a400-e4f73d2b6b8a` осталась в таблице `sessions` (`source='acp'`, `user_id=NULL`, `chat_id=NULL`). Сообщений на момент прогона 02.12 — `0` (LLM-ключ не задан: попытка отправки → `401` от MAI relay и `request_dump_*.json` с полным телом запроса). После прогона с ключом 03.12 в `state.db` уже **82 сообщения в 8 сессиях**, у всех `user_id=NULL`: `DELETE` чистит только API-запись, транскрипт остаётся. |

### Прогон с LLM-ключом (03.12.2026)

После установки `LLM_API_KEY` контейнер пересоздан (`docker compose up -d --force-recreate --no-deps backend`), `/ready` → `{"status":"ready"}`, ключ виден в окружении процесса.

| Что проверялось | Результат |
| --- | --- |
| Ответ модели на короткий вопрос | `200` за **1,5 с**; агент представился как AI-агент приёмной кампании МАИ |
| Поиск в синтетическом реестре ЕГЭ (MCP-инструмент) | `200` за **24,6 с**; по запросу «Иванов Алексей Иванович, 14.03.2008» вернул `candidate_id SYN-1001`, баллы 92/88/100, сумма 280 |
| Изоляция двух пользователей | **Провалена**: сессия B получила ФИО, дату рождения и направление из сессии A (см. SHC-06) |
| Изоляция памяти | **Провалена**: созданный агентом `memories/USER.md` содержит данные SYN-1001 и виден всем сессиям (см. SHC-07/08) |

Вывод для Недели 2: раздельные процессы `hermes-acp` изоляции не дают, потому что общими остаются три контура — `state.db` (поиск по всей истории), каталог `memories/` (общий файл пользователя) и отсутствие `user_id` в записях истории. Минимальный набор исправлений: `user_id` в `AgentSession` и в `state.db`, фильтр по нему в `session_search`, каталог памяти на пользователя, TTL/очистка `request_dump_*`.

### Проверки, которые выполнить не удалось (и причины)
1. **Живые диалоги с LLM на двух вымышленных анкетах и `scripts/e2e_minimal_agent.py` (20 проверок):** не выполнены, так как в `.env` не задан действующий ключ `LLM_API_KEY` для `https://api-ai.mai.ru/v1` (сервер возвращает `HTTP 401: LiteLLM Virtual Key expected`).
2. **Живая проверка Telegram Bot API (polling, `/start`, `/new` в реальном боте):** не выполнена, так как не задан `TELEGRAM_BOT_TOKEN`, а также зафиксирована несовместимость глобального `SSL_CERT_FILE=/app/certs/mai-api-ca-chain.pem` с проверкой сертификата `api.telegram.org`.
3. **Серверное кэширование префиксов промпта на стороне MAI relay:** из клиентского кода и локального стенда не проверяемо.
