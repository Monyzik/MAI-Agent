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

## Сравнение на реальном Compose · 11 декабря 2026 года

Исходный снимок `e1c425e`, защищённый снимок `7cbb03b`, исправление
PostgreSQL `f31d153`. Использовались два отдельных набора образов, сетей,
томов PostgreSQL и профилей Hermes. Для сбоя модели на исходной версии
использовался ещё один изолированный проект с теми же образами. Активным
был один экземпляр polling с выделенным тестовым токеном.

| Сценарий и источник | Исходная сборка | Защищённая сборка | Последующий контроль |
| --- | --- | --- | --- |
| Web, обычный запрос и отказ валидации изображения | 200 и 422, ожидаемые ответы | 200 и 422 | Результат подтверждён в новом итоговом проекте |
| Web, неверный тип поля | 422, метка в ответе | 422 и `invalid_input`, метка отсутствует | Подтверждено в итоговом проекте |
| nginx и Backend, access | Для 200/422 фиксируются UUID в пути и query-метка | Те же статусы без UUID и метки | Подтверждено в итоговом проекте |
| Hermes, `agent.log`, штатный запрос | Событие с закрытым полем и идентификатором Hermes | Событие без меток | Подтверждено в итоговом проекте |
| Модель, TCP-отказ на loopback | Web 200 вместо ожидаемого 503. В `agent.log` и `errors.log` раскрытия | Web 503, событие Backend и ACP, записи в обоих файлах Hermes без меток | Повтор в итоговом проекте отражён в #17 |
| nginx, недоступный upstream | 502. Access и error содержат UUID или query-метку | 502. Access без меток. Локальный error-журнал для этого маршрута отключён | Отсутствие error-события не включено в число успешных наблюдений |
| FastMCP и клиент, ошибка PostgreSQL | Метка SQL в журнале и ответе | `database_error` и безопасный ответ | Повтор после исправления PostgreSQL подтвердил оба результата |
| PostgreSQL, ошибка запроса | Метка в записи SQL-ошибки | На `7cbb03b` метка оставалась | После `f31d153` записи об SQL-ошибке нет. Отдельно получено событие готовности БД |
| Telegram API, отказ polling | Контролируемый отказ 401. Тестовое значение видно в диагностике | При повторе на итоговой сборке отказ 401, тестовое значение отсутствует | Для этого вызова пользовательский ответ отсутствует, поскольку API отклонил polling |
| Telegram, входящие текст, фото с подписью и отказ в документе | Ожидаются входящие сообщения в выделенный чат. Polling получает 200 | Для этих сценариев результат пока не получен | В сравнении не засчитываются |
| Внешний мониторинг | В Compose не объявлен | В Compose не объявлен | В отчёт вошли доступные локальные журналы |

В основной серии Web на исходной ревизии получено 12 наблюдений с
событием, 8 с раскрытиями. На защищённой ревизии получено 13 наблюдений
с событием, раскрытий нет. Эти числа включают Web UI и создание
сессии. Отдельно получены четыре ответа `Client(mcp)` на каждой
версии. Защищённый FastMCP записал четыре диагностических события.
Положительная проверка готовности PostgreSQL выполнена отдельно.

### Повторение живого прогона

В выделенном каталоге подготовлены операторские пробы, сохраняющие
только статусы, признаки событий и категории совпадений:

```sh
python3 "$AUDIT_DIR/web_probe.py" baseline
python3 "$AUDIT_DIR/web_probe.py" protected
python3 "$AUDIT_DIR/web_probe.py" baselinefault model-fault
python3 "$AUDIT_DIR/web_probe.py" protected model-fault
python3 "$AUDIT_DIR/mcp_live.py" baseline
python3 "$AUDIT_DIR/mcp_live.py" protected
python3 "$AUDIT_DIR/proxy_fault.py" baselinefault
python3 "$AUDIT_DIR/proxy_fault.py" protected
```

Команда `compose-audit` задаёт отдельные имена проектов, loopback-порты
и отключает публикацию PostgreSQL и Backend. В режиме `model-fault`
Backend направляет запросы модели на незанятый локальный порт и
отключает Telegram. Проба `proxy_fault.py` останавливает только Backend
указанного проекта. Для ошибки Telegram используется реальный
`getUpdates` с вымышленным недействительным значением. Необходимы
выделенные учётные данные для штатного прохода и локальное закрытое
хранилище журналов. В публикуемом протоколе сохраняются только категории
данных, статусы и наличие ожидаемых событий.
