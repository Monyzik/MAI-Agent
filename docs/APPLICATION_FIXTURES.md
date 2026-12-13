# Синтетические заявки для проверки чтения

Фикстуры содержат две пары «абитуриент и заявка» для базы `mai_agent`. Третий UUID зарезервирован для проверки отсутствующей записи. Заявки загружаются из отдельного SQL-файла после штатной инициализации баз. [SQL-фикстуры](../scripts/fixtures/synthetic_applications.sql) · [Схема таблиц](../backend/app/init_databases.py)

## Записи и поля

| Абитуриент | UUID абитуриента | UUID заявки | Название программы |
| --- | --- | --- | --- |
| `Synthetic applicant 1` | `00000000-0000-4000-8000-000000000011` | `00000000-0000-4000-8000-000000000001` | `Synthetic program 1` |
| `Synthetic applicant 2` | `00000000-0000-4000-8000-000000000012` | `00000000-0000-4000-8000-000000000002` | `Synthetic program 2` |

Поля строки `applications` для чтения по `id` включают `id`, `applicant_id`, `program_code`, `program_name`, `form`, `status`, `created_at` и `updated_at`. Штатный MCP-инструмент `sql_query` возвращает `columns`, `rows`, `row_count` и `limit`. В таблице ниже указаны поля, которые нужно попросить агента сообщить пользователю. [Инструмент чтения](../backend/app/mcp_tools.py)

| Существующая операция | Запись | Поля в источнике | Поля для ответа |
| --- | --- | --- | --- |
| `sql_query` по `applications.id` | `00000000-0000-4000-8000-000000000001` | Восемь полей заявки, одна строка | `program_code=01.03.01`, `form=budget`, `status=new` |
| `sql_query` по `applications.id` | `00000000-0000-4000-8000-000000000002` | Восемь полей заявки, одна строка | `program_code=09.03.01`, `form=paid`, `status=accepted` |
| `sql_query` по `applications.id` | `00000000-0000-4000-8000-000000000003` | Восемь имён столбцов, ноль строк | Сообщение «Заявка не найдена» |

## Воспроизведение на PostgreSQL

Выполни в PowerShell из корня репозитория. Одноразовый запуск сервиса `postgres` из текущего Compose использует том `mai-task4_postgres_data`. Алиас `postgres` даёт контейнеру backend доступ к базе внутри сети Compose. Порт на хосте не публикуется.

```powershell
docker compose -p mai-task4 run -d --name mai-task4-postgres --use-aliases postgres
```

Когда PostgreSQL получит статус `healthy`, собери образ backend и выполни штатную инициализацию баз. Она создаёт таблицы `mai_agent` и отдельно загружает реестр в `mai_fis_gia`. Для этого прогона ключ модели не нужен.

```powershell
docker inspect --format '{{.State.Health.Status}}' mai-task4-postgres
docker compose -p mai-task4 build backend
docker compose -p mai-task4 run --rm --no-deps backend python -m app.init_databases
```

Загрузи две тестовые заявки. Эту команду можно выполнить повторно с теми же UUID.

```powershell
Get-Content -Raw scripts/fixtures/synthetic_applications.sql |
    docker exec -i mai-task4-postgres sh -c 'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d mai_agent'
```

Выполни тот же запрос чтения по очереди для трёх UUID. Ожидаются одна строка, одна строка и ноль строк. Для вызова через MCP передай этот SELECT параметром `sql` в `sql_query` и укажи `limit=1`.

```powershell
$applicationIds = @(
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000002',
    '00000000-0000-4000-8000-000000000003'
)
foreach ($applicationId in $applicationIds) {
    Write-Output $applicationId
    @"
SELECT id, applicant_id, program_code, program_name, form, status, created_at, updated_at
FROM applications
WHERE id = '$applicationId';
"@ | docker exec -i mai-task4-postgres sh -c 'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d mai_agent'
}
```

## Результат проверки

На PostgreSQL 16.16 с отдельным томом `mai-task4_postgres_data` загрузка прошла дважды. Повторный запуск сохранил две пары с теми же UUID, кодами программ, формами и статусами. Для штатного `sql_query` фактические значения `row_count` составили `1`, `1` и `0` соответственно. Для отсутствующего UUID инструмент вернул `rows=[]` и сохранил все восемь имён в `columns`.

При повторной работе с уже запущенным контейнером начни с команды загрузки. Если контейнер остановлен, запусти его командой `docker start mai-task4-postgres` и дождись статуса `healthy`.
