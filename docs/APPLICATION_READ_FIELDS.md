# Поля заявки в ответах sql_query и Hermes (#10)

Проверены две существующие заявки из [фикстур #4](../scripts/fixtures/synthetic_applications.sql) на PostgreSQL 16.16 в базе `mai_agent` проекта Compose `mai-task4`. По [таблице полей #4](APPLICATION_FIXTURES.md#записи-и-поля) пользователю нужны код программы (`program_code`), форма обучения (`form`) и статус (`status`).

## Наблюдаемый состав ответов

Оба вызова `sql_query(sql=…, limit=1)` вернули ключи `columns`, `rows`, `row_count` и `limit`. В каждом ответе `row_count=1` и `limit=1`. Список `columns` совпал с полями единственной строки в `rows`. [Инструмент](../backend/app/mcp_tools.py) · [Схема](../backend/app/init_databases.py)

| Операция | Поля строки результата инструмента | Поля в тексте для пользователя |
| --- | --- | --- |
| Чтение заявки `…001` по `applications.id` | `id`, `applicant_id`, `program_code`, `program_name`, `form`, `status`, `created_at`, `updated_at` | `program_code` (01.03.01), `program_name` (Synthetic program 1), `form` (budget), `status` (new). Также сообщено, что найдена одна запись (`row_count`). |
| Чтение заявки `…002` по `applications.id` | `id`, `applicant_id`, `program_code`, `program_name`, `form`, `status`, `created_at`, `updated_at` | `program_code` (09.03.01), `program_name` (Synthetic program 2), `form` (paid), `status` (accepted). Также сообщено, что найдена одна запись (`row_count`). |

В первом прогоне оба ответа содержали три поля, нужные по #4. Дополнительно Hermes показал `program_name` и пересказал `row_count`. В обоих ответах `id`, `applicant_id`, `created_at` и `updated_at` дошли до агента в результате инструмента. Эти четыре поля в тексте первого прогона не появились.

При повторе команд из этого протокола параметры вызова и поля MCP совпали с первым прогоном. В ответе по `…001` Hermes показал три нужных поля, `program_name` и даты из `created_at` и `updated_at`. По `…002` он показал три нужных поля и UUID заявки. Этот UUID был и в исходном сообщении пользователя, и в результате инструмента, поэтому по тексту ответа его источник не установить. `applicant_id` в пользовательском тексте обоих прогонов не появился.

Для [#9](https://github.com/Monyzik/MAI-Agent/issues/9) зафиксирована точка передачи всех выбранных полей агенту (`sql_query` → результат MCP). В качестве сценариев для [#15](https://github.com/Monyzik/MAI-Agent/issues/15) зафиксирован вывод названия программы, числа строк, дат и UUID в тексте Hermes. Состав строки `rows` зависит от списка столбцов в SELECT. Состав пользовательского текста различался при повторе с тем же запросом.

## Воспроизведение

1. Подними изолированный PostgreSQL, собери backend и загрузи заявки по [инструкции #4](APPLICATION_FIXTURES.md#воспроизведение-на-postgresql).
2. Настрой `LLM_API_KEY` в локальном `.env`. Если для MAI relay нужна цепочка CA, укажи `AI_API_CA_BUNDLE=/app/certs/mai-api-ca-chain.pem`. Запусти backend в сети тестового Compose без публикации портов.

   ```powershell
   docker compose -p mai-task4 run -d --no-deps --use-aliases --name mai-task10-backend -e TELEGRAM_BOT_TOKEN= backend
   docker inspect --format '{{.State.Health.Status}}' mai-task10-backend
   ```

3. После статуса `healthy` выполни из корня репозитория в PowerShell. Для каждой заявки команда создаёт отдельную сессию. Она печатает текст ответа из API чата, фактические аргументы и поля результата `sql_query` из журнала этой синтетической сессии Hermes.

   ```powershell
   @'
   import json
   import sqlite3
   from urllib.request import Request, urlopen


   def post(path, payload):
       request = Request(
           "http://127.0.0.1:8000" + path,
           data=json.dumps(payload).encode(),
           headers={"Content-Type": "application/json"},
       )
       with urlopen(request, timeout=240) as response:
           return json.load(response)


   for suffix in ("001", "002"):
       application_id = "00000000-0000-4000-8000-000000000" + suffix
       query = (
           "SELECT id, applicant_id, program_code, program_name, form, status, created_at, updated_at "
           f"FROM applications WHERE id = '{application_id}'"
       )
       session = post("/chat/sessions", {})
       prompt = (
           f"Вызови sql_query с limit=1 и запросом {query}. "
           "Сообщи код программы, форму обучения и статус заявки."
       )
       reply = post(f"/chat/sessions/{session['id']}/messages", {"content": prompt})
       print(suffix, "assistant", reply["content"])

       with sqlite3.connect("file:/root/.hermes/state.db?mode=ro", uri=True) as db:
           arguments, results = {}, []
           for call_id, calls, name, content in db.execute(
               "SELECT tool_call_id, tool_calls, tool_name, "
               "CASE WHEN role = 'tool' THEN content END FROM messages "
               "WHERE session_id = ? AND (tool_calls IS NOT NULL OR role = 'tool') ORDER BY id",
               (session["hermes_session_id"],),
           ):
               for call in json.loads(calls or "[]"):
                   if call["function"]["name"] == "mcp__mai_agent__sql_query":
                       arguments[call["id"]] = json.loads(call["function"]["arguments"])
               if name == "mcp__mai_agent__sql_query":
                   payload = next(line for line in content.splitlines() if line.startswith("{"))
                   results.append((call_id, json.loads(payload)["structuredContent"]))
           assert results, "No sql_query result in this session"
           for call_id, result in results:
               print("sql_query", arguments[call_id], list(result), result["columns"], result["row_count"])
   '@ | docker exec -i mai-task10-backend python -
   ```
