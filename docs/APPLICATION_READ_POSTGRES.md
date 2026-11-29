# Приёмка чтения заявки на PostgreSQL (#19)

[Скрипт проверки](../scripts/check_application_postgres.py) вызывает штатный MCP-инструмент `sql_query` через клиент FastMCP внутри контейнера backend. Он повторяет три сценария [#15](APPLICATION_READ_RESPONSES.md) на [SQL-фикстурах #4](../scripts/fixtures/synthetic_applications.sql). [Протокол #10](APPLICATION_READ_FIELDS.md) описывает исходный путь чтения и контракт инструмента. Штатный `pytest` подставляет SQLite. Этот прогон обращается к базе `mai_agent` в PostgreSQL из текущего Compose.

## Воспроизведение

Выполни команды в PowerShell из корня репозитория. Проект Compose `mai-task19-pg` использует отдельный том `mai-task19-pg_postgres_data`. Контейнер PostgreSQL доступен backend по адресу `postgres` во внутренней сети Compose.

```powershell
docker compose -p mai-task19-pg run -d --name mai-task19-pg-postgres --use-aliases postgres
docker inspect --format '{{.State.Health.Status}}' mai-task19-pg-postgres
```

Дождись статуса `healthy`, затем собери backend, инициализируй базы и загрузи фикстуры заявок.

```powershell
docker compose -p mai-task19-pg build backend
docker compose -p mai-task19-pg run --rm --no-deps backend python -m app.init_databases
Get-Content -Raw scripts/fixtures/synthetic_applications.sql |
    docker exec -i mai-task19-pg-postgres sh -c 'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d mai_agent'
```

Запусти проверку. Для этого вызова достаточно локального MCP внутри контейнера. Ключ модели не нужен.

```powershell
docker compose -p mai-task19-pg run --rm --no-deps -T -e PYTHONPATH=/app -v "$($PWD.Path)/scripts:/checks:ro" backend python /checks/check_application_postgres.py
```

Команду загрузки можно повторить на том же стенде. После проверки PostgreSQL можно остановить командой `docker stop mai-task19-pg-postgres`. Для повтора с сохранёнными данными запусти контейнер через `docker start mai-task19-pg-postgres` и дождись статуса `healthy`.

## Параметры и результаты

Вызов `sql_query` получает `limit=1` и запрос `sql` со списком столбцов из штатного сценария #15. Вместо `<UUID>` скрипт подставляет идентификатор каждого сценария.

```sql
SELECT program_code, form, status
FROM applications
WHERE id = '<UUID>'
```

На PostgreSQL 16.16 в базе `mai_agent` фактический результат каждого вызова совпал с ожидаемым. Во всех случаях получены ключи `columns`, `rows`, `row_count`, `limit`, имена `program_code`, `form`, `status` в `columns` и значение `limit=1`.

| UUID заявки | Ожидаемый ответ | Фактический ответ |
| --- | --- | --- |
| `00000000-0000-4000-8000-000000000001` | `row_count=1`, одна строка с `program_code`, `form`, `status`. | `row_count=1`, `program_code=01.03.01`, `form=budget`, `status=new`. |
| `00000000-0000-4000-8000-000000000002` | `row_count=1`, одна строка с `program_code`, `form`, `status`. | `row_count=1`, `program_code=09.03.01`, `form=paid`, `status=accepted`. |
| `00000000-0000-4000-8000-000000000003` | `row_count=0`, пустой `rows`, три имени в `columns`. | `row_count=0`, `rows=[]`, `columns=["program_code","form","status"]`. |

Итоговые сообщения Hermes для этих заявок приведены в [отдельном прогоне #15](APPLICATION_READ_RESPONSES.md#ожидания-и-фактические-результаты-после-правки).
