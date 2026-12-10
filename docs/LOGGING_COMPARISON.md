# Сравнение журналов до и после защиты · #13

10 декабря 2026 года, два повтора на каждую версию. База [e1c425e](https://github.com/Monyzik/MAI-Agent/commit/e1c425e0e0d0014153de9c8bc419c2426bc049ec) из [протокола #5](LOGGING_BASELINE.md), защита [7cbb03b](LOGGING_PROTECTION.md) из #7. Один и тот же [сценарий](../scripts/audit_logging.py) запускается в новом процессе на каждом дереве.

**19 сценариев, 39 пар «сценарий × источник» на версию.** До защиты в 22 парах видны контрольные значения. После защиты — 0 из 39, ожидаемый диагностический признак или ответ получен в 39 из 39. Два прогона совпали по всем полям. Три уровня файловой записи проверяют форматирование независимо от поведения модели.

## Условия и повторение

Python 3.12.16, FastAPI 0.167.0, Uvicorn 0.56.0, FastMCP 2.14.7, SQLAlchemy 2.1.10, SQLite, nginx 1.31.11, файловые обработчики Hermes 0.19.0. Проверено на Windows. Для повтора нужны установленный nginx и отдельное окружение Python с зависимостями Backend, test и модулем hermes_logging из указанной версии Hermes. В Linux можно установить зависимости командой `python -m pip install './backend[test,hermes]'` в свежем venv. Команды ниже для Bash из корня ветки #13 или #17.

```bash
set -eu
nginx_bin="$(command -v nginx)"
temp="$(mktemp -d)"
git worktree add --detach "$temp/before" e1c425e0e0d0014153de9c8bc419c2426bc049ec
git worktree add --detach "$temp/after" 7cbb03b
for n in 1 2; do
  python scripts/audit_logging.py --nginx "$nginx_bin" --root "$temp/before" --baseline > "$temp/before-$n.json"
  python scripts/audit_logging.py --nginx "$nginx_bin" --root "$temp/after" > "$temp/after-$n.json"
done
cmp "$temp/before-1.json" "$temp/before-2.json"
cmp "$temp/after-1.json" "$temp/after-2.json"
git worktree remove "$temp/before"
git worktree remove "$temp/after"
```

Скрипт создаёт временную БД, профиль и каталоги nginx. Слушатели привязаны к loopback. У nginx заменены порт, адрес upstream и пути файлов. Проверяется реальный access_log. Telegram использует MockTransport, Web получает заданный результат или отказ на границе менеджера. Отдельный тест ACP вызывает менеджер с имитацией соединения. Для ФИС загружается одна вымышленная запись и проверяется балл. FastMCP Client выполняет запросы через протокол, включая ошибку отсутствующей таблицы. В файловых тестах запись с тестовым контекстом проходит через очередь Hermes. В отчёт не выводятся строки логов и сообщения.

Без `--baseline` ненулевой код возврата означает утечку, отсутствие ожидаемого признака, потерю кода ошибки либо сбой прогона. При сравнении исходной версии флаг разрешает фиксировать утечки. Неполный набор измерений всегда считается ошибкой.

## Наблюдения

В колонках версий указаны исход, наличие ожидаемого признака (+/−) и категории найденных меток. Прочерк вместо категории означает отсутствие совпадений. Минус у исходной версии означает, что проверяемого события с нужными полями нет. Там могут быть записи старого формата. Для ответов проверяются получение ответа и его форма. `field` — закрытое поле, подпись, имя файла, SQL или текст исключения, `query` — отдельная метка URL, `uuid` — сессия, `token` — тестовый токен, `chat` — номер чата. В проверках Telegram учтены и сообщения HTTPX. Время и строки запросов не публикуются.

| Сценарий | Источник | До · e1c425e | После · 7cbb03b | Повтор обеих версий |
|---|---|---|---|---|
| web_ok | nginx | 200 · + · query, uuid | 200 · + · — | совпал |
| web_ok | uvicorn | 200 · + · query, uuid | 200 · + · — | совпал |
| web_ok | backend | 200 · − · — | 200 · + · — | совпал |
| web_ok | web_reply | 200 · + · — | 200 · + · — | совпал |
| web_invalid | nginx | 422 · + · query, uuid | 422 · + · — | совпал |
| web_invalid | uvicorn | 422 · + · query, uuid | 422 · + · — | совпал |
| web_invalid | backend | 422 · − · — | 422 · + · — | совпал |
| web_invalid | web_reply | 422 · + · field | 422 · + · — | совпал |
| web_model | nginx | 503 · + · query, uuid | 503 · + · — | совпал |
| web_model | uvicorn | 503 · + · query, uuid | 503 · + · — | совпал |
| web_model | backend | 503 · − · — | 503 · + · — | совпал |
| web_model | web_reply | 503 · + · field | 503 · + · — | совпал |
| tg_text | telegram | success · − · field, uuid, token, chat | success · + · — | совпал |
| tg_text | tg_reply | success · + · — | success · + · — | совпал |
| tg_photo | telegram | success · − · field, uuid, token, chat | success · + · — | совпал |
| tg_photo | tg_reply | success · + · — | success · + · — | совпал |
| tg_document | telegram | rejected · − · token | rejected · + · — | совпал |
| tg_document | tg_reply | rejected · + · — | rejected · + · — | совпал |
| tg_large | telegram | rejected · − · field, token, chat | rejected · + · — | совпал |
| tg_large | tg_reply | rejected · + · — | rejected · + · — | совпал |
| tg_model | telegram | error · − · field, uuid, token, chat | error · + · — | совпал |
| tg_model | tg_reply | error · + · field | error · + · — | совпал |
| tg_api | telegram | error · − · field, token, chat | error · + · — | совпал |
| tg_api | tg_reply | no_reply · − · — | error · + · — | совпал |
| fis_search | fastmcp | success · − · — | success · + · — | совпал |
| sql_ok | fastmcp | success · − · — | success · + · — | совпал |
| sql_ok | mcp_reply | success · + · — | success · + · — | совпал |
| sql_invalid | fastmcp | rejected · − · — | rejected · + · — | совпал |
| sql_invalid | mcp_reply | rejected · + · — | rejected · + · — | совпал |
| sql_db | fastmcp | error · − · field | error · + · — | совпал |
| sql_db | mcp_reply | error · + · field | error · + · — | совпал |
| acp_ok | acp | success · − · — | success · + · — | совпал |
| acp_refused | acp | rejected · − · — | rejected · + · — | совпал |
| acp_error | acp | error · − · — | error · + · — | совпал |
| file_info | agent.log | INFO · + · field, uuid | INFO · + · — | совпал |
| file_warning | agent.log | WARNING · + · field, uuid | WARNING · + · — | совпал |
| file_warning | errors.log | WARNING · + · field, uuid | WARNING · + · — | совпал |
| file_error | agent.log | ERROR · + · field, uuid | ERROR · + · — | совпал |
| file_error | errors.log | ERROR · + · field, uuid | ERROR · + · — | совпал |

### Ограничения

При ошибке getFile исходная версия оставляла обновление на повтор без ответа. Теперь при доступном sendMessage клиент получает безопасное уведомление. Недоступность самой доставки проверяет отдельный тест #7. Успешное содержимое ФИС предназначено для инструмента, в таблице проверяется только журнал этого поиска.

Рабочая модель, внешний Telegram, контейнеры Docker, PostgreSQL и профиль реального пользователя не проверялись. Нет доступа к WSL и Docker, внешние ключи не используются. В Compose нет отдельного агрегатора. Результаты для agent.log и errors.log относятся к реальным обработчикам во временном профиле и искусственным событиям, без сквозного запуска агента.
