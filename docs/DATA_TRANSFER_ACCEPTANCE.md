# Частичная приёмка #18 · MAI-Agent · 14 декабря 2026

- **Фильтрация (#14)** — запущенный Docker-стенд на `latest` возвращает поля личности в двух MCP-вызовах. Отдельный образ `03cdee5-acceptance` выдаёт сокращённые ответы. Фото, ссылки и перенос после подтверждения проверены в E2E с имитаторами.
- **Внешняя передача (#29)** — доставка файла, ограничения инструментов и область ключа на действующем стенде не подтверждены. Изолированный прогон ветки #29 зарегистрировал ноль обращений к получателю файла.
- **Служебные входы (#30)** — локальный FastMCP работает. Изолированный протокол PR #34 подтверждает HTTPS и ограничения доступа в своей сети. Внешний периметр действующего стенда не проверен.

**Приёмка частичная.** Стенд задачи #18 — Docker Compose `mai-acceptance-local` с Web на `http://127.0.0.1:15173/` и Backend на `latest`. Контейнер `mai-acceptance-fixed` с образом `03cdee5-acceptance` запущен отдельно для сравнения. Для текущей сдачи используется HTTP внутри локального Docker-стенда. HTTPS из #30 описан как результат исторического прогона. Реальные MAI relay и Telegram в текущей конфигурации не подключены. [#18](https://github.com/Monyzik/MAI-Agent/issues/18) · [#14](https://github.com/Monyzik/MAI-Agent/issues/14) · [Отчёт #14](../data-minimization-verification.md) · [#29](https://github.com/Monyzik/MAI-Agent/issues/29) · [PR #33](https://github.com/Monyzik/MAI-Agent/pull/33) · [#30](https://github.com/Monyzik/MAI-Agent/issues/30) · [PR #34](https://github.com/Monyzik/MAI-Agent/pull/34)

Повтор на работающих Docker-контейнерах дал HTTP 200 для Web и для `/health` обоих Backend. Два MCP-вызова выполнены внутри каждого контейнера через `127.0.0.1:8000/mcp`. В `latest` снова наблюдались `full_name` и `date_of_birth`, в `mai-acceptance-fixed` оба поля отсутствовали. Compose и отдельный Backend оставлены запущенными. У отдельного Backend `--network none`, синтетическая SQLite хранится в `/tmp`, порты не опубликованы.

## Повторная сверка готовности

| Пункт | Фактический результат повтора | Статус |
| --- | --- | --- |
| Паспорт запущенного локального стенда | SHA-256 `12f1f41240c95c8a08aa85b5aa5737671748485ae0dc797c2d02eec3bdbdcd5c` совпал в смонтированном томе и исходном образе. Все 14 файлов Python в Backend совпали со снимком `7c8998a` с учётом окончаний строк. Четыре одноимённых файла отличаются от `03cdee5`, четыре новых файла отсутствуют. | Содержимое локального образа отличается от исправленного коммита. Происхождение образа по журналу сборки не подтверждено. |
| #14, исправленный код на PostgreSQL | В отдельной синтетической БД парный сценарий `03cdee5` завершился с кодом 0. Из Web и Telegram после неоднозначности и отказа оставалось 0 записей переноса, подтверждение создавало одну связанную пару, повтор оставлял строки без изменений. На подтверждении и повторе 0 запросов к имитатору модели. Ссылки очищены, штатные изображения дошли без меток, повреждённые вложения вызвали 0 запросов. | Локальный повтор закрыт. |
| #14, запущенный локальный образ | Два штатных вызова FastMCP по `http://127.0.0.1:18000/mcp` выявили различие. Ожидание для списка — `candidates[].candidate_id`, для чтения — `results[].{subject,year,score}`. Фактически в списке дополнительно `full_name,date_of_birth`, а в ответе чтения — `candidate_id,full_name,date_of_birth`. Проверены только имена полей на синтетических данных. | Запущенный образ не проходит минимизацию этих двух путей. |
| #29, шлюз и внешние страницы | Два теста из `origin/task-29-hermes-egress` прошли с имитаторами. Они проверяют добавление ключа на фиксированном HTTPS-маршруте модели и GET к официальной странице без передачи входных данных, с отклонением перенаправления. | Локальные компонентные проверки пройдены. Действующий получатель файла, ключ и профиль стенда открыты. |
| #30, рабочие роли | Скрипты `origin/Task30` на отдельном PostgreSQL pg16 подтвердили 3 штатных входа и 6 отказов между БД, запрет изменения схемы у Backend, чтение ФИС и запрет записи, DDL/DML в БД агента с откатом. В этом запуске вызов MCP в скрипте проверки ролей не выполнялся. | Локальная матрица PostgreSQL пройдена. |
| #30, локальный HTTP-маршрут | Web на `127.0.0.1:15173` вернул 200. GET `/mcp` через nginx вернул 301, GET `/mcp/` — 307. Ожидаемого для внешнего профиля 404 локальный nginx не вернул. Штатный MCP на loopback Backend ответил на два чтения. Команда `docker port` не показала публикации порта PostgreSQL основного Compose-проекта. | Проверен локальный HTTP-профиль. Внешний HTTPS и запрет TCP из согласованной внешней точки открыты. |

Повтор #14 выполнен из корня репозитория с установленным Hermes ACP и отдельным PostgreSQL на loopback. Оба парных запуска завершились с кодом 0. После них в PostgreSQL осталось 0 временных баз `mai_verify_*`, вспомогательный контейнер остановлен.

```powershell
$maiPython = '.\backend\.venv\data-minimization\Scripts\python.exe'
$maiPostgresPort = 15433 # Укажите порт отдельной синтетической PostgreSQL из сценария #14.
& $maiPython -B scripts/verify_hermes_e2e.py --compare-ref 03cdee5 --postgres-port $maiPostgresPort
& $maiPython -B scripts/verify_hermes_e2e.py --compare-ref 277729d --postgres-port $maiPostgresPort
```

## Сверка запущенного образа с исправленным коммитом

По `docker inspect` контейнер Backend использует Image ID `sha256:cb555285d2cd4bfd3a9a9c77a98971ef118799c1acc775b156470a7142b16920`. Образ с тегом `mai-agent-backend:latest` создан 29 ноября 2026 года в 16:27:24 МСК. Образ frontend `sha256:5713f3e9daa1873e13f9f84f6595c0da7fa270930460af428b8f9b33a5723a69` создан в 16:27:28 МСК. Метки обоих образов указывают Compose-проект сборки `mai-agent`. Контейнеры запущены проектом `mai-acceptance-local` с `docker-compose.yml` и `compose.acceptance.local.yml`. В образах и контейнерах нет OCI-метки ревизии, запись сборки с привязкой к Git недоступна.

Хеши всех 14 файлов Python из `/app/app` совпали с локальным Git-снимком `7c8998aa1b9e98e4bd531686eeab1e58f8d6b249` после учёта LF и CRLF. От `03cdee5aa92c0adb67108375c4a42180bbc519b4` отличаются `hermes_client.py`, `mcp_tools.py`, `routers/chat.py` и `telegram_service.py`. В контейнере отсутствуют добавленные в этом снимке `chat_images.py`, `chat_links.py`, `chat_privacy.py` и `ege_confirmation.py`. SHA-256 `mcp_tools.py` контейнера — `b503e81b68f1eb56e523ba68f120fecd7ef623f979f97e5e52d6fd16e42bef23`; в `03cdee5` — `2afbf2d326801d45f81cc7b624136d6cd5286177e0b0f3ba90425c1a26fddc15` для LF и `268a9c3a7f262eba59913e5a3ad810da910a51d787b749905b6417a7a63bf05a` для CRLF. Совпадение файлов устанавливает снимок исходников Backend в образе. Точное происхождение сборки и причина, по которой тег сохраняет этот снимок, не подтверждены.

### Два одинаковых MCP-вызова

В запущенном контейнере использован штатный FastMCP по `http://127.0.0.1:18000/mcp` с PostgreSQL. Для повтора из `git archive 03cdee5aa92c0adb67108375c4a42180bbc519b4 backend` извлечён код во временный каталог. В отдельной SQLite загружен штатный синтетический JSON. Вызовы выполнены через `fastmcp.Client(mcp)` внутри процесса. Проверено, что модуль загружен из временного архива. В обеих средах первым участником списка оказался `SYN-1001`.

| MCP-вызов и аргументы | Запущенный контейнер, HTTP и PostgreSQL | Исправленный коммит, FastMCP и SQLite |
| --- | --- | --- |
| `list_synthetic_ege_candidates(limit=1, offset=0)` | Верхний уровень `candidates, limit, offset, total`. В `candidates[]` — `candidate_id, date_of_birth, full_name`. | Верхний уровень `candidates, limit, offset, total`. В `candidates[]` — только `candidate_id`. Проверка пройдена. |
| `get_synthetic_ege_results(candidate_id="SYN-1001")` | Верхний уровень `candidate_id, date_of_birth, full_name, results`. В `results[]` — `score, subject, year`. | Верхний уровень `results`. В `results[]` — `score, subject, year`. Проверка пройдена. |

Различие подтверждено на тех же входных аргументах. Исправленный путь также прошёл ранее выполненный парный E2E с PostgreSQL. При подготовке отдельной SQLite вызов `app.init_databases.main()` остановился на `InvalidRequestError: A transaction is already begun on this Session`. Для успешного повтора применены `Base.metadata.create_all` и штатный `load_fixture` в свежей сессии. Сбой начальной загрузки относится к этому SQLite-пути, причина его наличия в истории проекта не устанавливалась.

### Повтор через HTTP на отдельном образе Backend

| Образ Backend | Исходники, метаданные и среда |
| --- | --- |
| Запущенный `mai-agent-backend:latest` | Image ID `sha256:cb555285d2cd4bfd3a9a9c77a98971ef118799c1acc775b156470a7142b16920`. Все 14 файлов Python совпадают со снимком `7c8998aa1b9e98e4bd531686eeab1e58f8d6b249`; ревизия сборки не задокументирована. PostgreSQL, штатный HTTP MCP на `127.0.0.1:18000`. |
| Отдельный `mai-agent-backend:03cdee5-acceptance` | Image ID `sha256:99487dd8061db14e374e0b5b79761943d544293fea89c213ebdb3f2eeef6be2e`. Метка ревизии `03cdee5aa92c0adb67108375c4a42180bbc519b4`. Код, миграции, фикстуры и профиль Hermes извлечены через `git archive 03cdee5:backend`. Рабочий каталог `/opt/mai-backend`. SHA-256 загруженного `mcp_tools.py` после нормализации CRLF в LF совпал с Git. |

Штатный Dockerfile не завершил скачивание зависимостей: `pip` отклонил пакет из-за несовпадения контрольной суммы. Приёмочный образ собран без сети поверх зависимостей существующего Image ID. `pyproject.toml` между `7c8998a` и `03cdee5` совпадает, `pip check` завершился успешно. Этот прогон подтверждает работу кода из `03cdee5` с установленными зависимостями базового образа.

Приёмочный контейнер запущен с `--network none --read-only --tmpfs /tmp:rw,nosuid,nodev`, без опубликованных портов и томов действующего чата. SQLite создана в `/tmp`, штатная фикстура загружена через `load_fixture`. Uvicorn и клиент FastMCP использовали внутренний loopback `127.0.0.1:8000`. `/health` вернул 200. Значения ФИО и дат в протокол не выводились.

| Штатный MCP-вызов | Фактические поля `latest` | Фактические поля `03cdee5-acceptance` |
| --- | --- | --- |
| `list_synthetic_ege_candidates(limit=1, offset=0)` | `candidates, limit, offset, total`. В `candidates[]`: `candidate_id, date_of_birth, full_name`. | `candidates, limit, offset, total`. В `candidates[]`: `candidate_id`. ФИО и даты рождения нет. |
| `get_synthetic_ege_results(candidate_id="SYN-1001")` | `candidate_id, date_of_birth, full_name, results`. В `results[]`: `score, subject, year`. | `results`. В `results[]`: `score, subject, year`. ФИО и даты рождения нет. |

Оба вызова на отдельном образе прошли с HTTP 200 и подтвердили ожидаемый состав полей. При закрытии MCP-сессии в журнале зарегистрирован `anyio.ClosedResourceError` в SSE writer после получения обоих ответов. Тест завершился с кодом 0. Одноразовый контейнер завершён, образ с отдельным тегом сохранён. После теста `latest` и работающий Backend сохранили исходный Image ID.

### nginx и маршруты MCP

`nginx -T` в запущенном frontend показал `/etc/nginx/nginx.conf` и сервер из `/etc/nginx/conf.d/default.conf` с `listen 80`, `server_name _` и `location /mcp/ { proxy_pass http://backend:8000/mcp/; }`. Хеш `default.conf` — `2786636a87633a0adcad28a9c4b8b9fcfe8957b8ccd128338834f5c75c1ec03f`. Он совпал с `frontend/nginx.conf` в `7c8998a` с CRLF. Сняты исходные заголовки `Location`, переходы не выполнялись.

| GET URL | HTTP | Location |
| --- | --- | --- |
| `http://127.0.0.1:15173/mcp` | 301 | `http://127.0.0.1/mcp/` |
| `http://127.0.0.1:15173/mcp/` | 307 | `http://backend:8000/mcp` |
| `http://127.0.0.1:15173/mcp/probe` | 404 | Отсутствует |
| `http://127.0.0.1:18000/mcp/` напрямую к Backend | 307 | `http://127.0.0.1:18000/mcp` |

301 соответствует правилу nginx для запроса без завершающего слеша к префиксному проксируемому маршруту `/mcp/`. В зафиксированном `Location` порт 15173 отсутствует. Отдельный механизм выбора порта в ответе не проверялся. Прямой запрос к Backend подтверждает, что он возвращает 307 с `/mcp/` на `/mcp`. Через прокси в заголовке указан внутренний `backend:8000`. Внешний профиль из протокола #30 (`607ac76`) использует `listen 443 ssl` и отдельные `location = /mcp` и `location ^~ /mcp/`, обе возвращают 404 до обращения к Backend. Служебный MCP настроен на `http://127.0.0.1:8000/mcp` с `MCP_LOOPBACK_ONLY=true`. Таким образом, текущие перенаправления подтверждены для локального профиля с проксированием MCP. Применение внешнего профиля к Docker-стенду не подтверждено.

Из корня репозитория, PowerShell, для повтора HTTP-проверок на данном локальном Compose и чтения конфигурации контейнера:

```powershell
docker exec mai-acceptance-local-frontend-1 nginx -T
foreach ($maiPath in @('/mcp', '/mcp/', '/mcp/probe')) {
    curl.exe --noproxy '*' -sS --max-time 10 -o NUL -w "%{url_effective} %{http_code} Location=%header{location}\n" "http://127.0.0.1:15173$maiPath"
}
curl.exe --noproxy '*' -sS --max-time 10 -o NUL -w "%{url_effective} %{http_code} Location=%header{location}\n" http://127.0.0.1:18000/mcp/
git show origin/Task30:frontend/nginx.conf
git show origin/Task30:frontend/nginx/tls-listener.conf
```

## Паспорт сборки и профиля

| Параметр | Доступное подтверждение |
| --- | --- |
| Действующая локальная сборка | ID и дайджесты образов приведены в разделе «Повторное локальное развёртывание». Hermes ACP установлен в Backend. Файлы Backend соответствуют снимку `7c8998a`; запись сборки с точной Git-ревизией отсутствует. |
| Эффективный профиль локального стенда | По конфигурации локального запуска профиль размещён в `/root/.hermes`, куда подключён том `mai-acceptance-local_hermes_home`. `SOUL.md` по этому пути совпал по SHA-256 с файлом в исходном образе. Историческая подстановка профиля в отдельный том описана в отчёте #14. |
| Профиль локального E2E | Windows, Python 3.13.9, Hermes ACP 0.19.0 из `backend/.venv/data-minimization`, временный `HERMES_HOME`, Backend на loopback HTTP, SQLite, локальный имитатор модели, подменённый транспорт Bot API. Парный режим извлекает Backend и профиль через `git archive`. |
| Схема в рабочем HEAD | `backend/Dockerfile` копирует профиль в `/root/.hermes`. `docker-compose.yml` монтирует туда `hermes_home`, поэтому содержимое сохранённого тома определяет то, что видит процесс. В рабочем HEAD опубликованы порты Compose и в nginx есть прокси для `/mcp/`. Это статическая сверка файлов рабочей ветки. |
| Схема #29 | `origin/task-29-hermes-egress` (`7d7c91e`), документ `docs/HERMES_EGRESS.md` и Compose. Hermes с `network_mode: none`, ACP и egress через Unix-сокеты, `hermes_state` в `/home/hermes/.hermes`, исходный профиль образа в `/opt/hermes-profile`. |
| Схема #30 | `origin/Task30` (`607ac76`), `docs/EXTERNAL_PERIMETER.md`. Во внешнем профиле nginx публикует HTTPS и обслуживает чат, MCP разрешён с loopback Backend, PostgreSQL во внутренней сети `data` без опубликованного порта. PR #34 сообщает о merge `02f912e`. На проверенном Docker-стенде наблюдался локальный HTTP. Применение внешнего TLS-профиля не подтверждено. |

SHA-256 вычислены по байтам файла из Git без преобразования окончаний строк. Источник — `git show <ref>:backend/hermes-profile/SOUL.md`.

| Ссылка | SHA-256 |
| --- | --- |
| `HEAD 03cdee5`, `task-14-data-minimization-verification a48e0a6` | `c408d585db59d6d094a23c6d8be7f8d25235aec8c043c8010436cfdcdcc23ac8` |
| Локальный `origin/main 7c8998a`, `origin/Task30 607ac76` | `415ba5b6c332434771a42933d9ba077e684dda8edbb5e75197f3e73d9b3191e6` |
| `origin/task-29-hermes-egress 7d7c91e` | `763ad08f60e10bfbd66fdb706c75558cf783a2dc0cb2759e4ab06b69d172c40a` |
| Рабочий файл Windows, `Get-FileHash` | `18e6492642988ccb53dc65301f3629dcd9893ed50ae04cea4f51ad9f37b6f1d1`. Файл Git не помечен изменённым. При сравнении с образом сохранять исходные байты и учитывать окончания строк. |

## Матрица передачи

`latest` — действующий локальный Docker Compose с PostgreSQL и старым Backend. `03cdee5-acceptance` — отдельный Docker-образ из архива исправленного кода с SQLite и MCP через HTTP внутри контейнера. E2E — другой локальный запуск из исходников с реальными Backend, Hermes ACP и FastMCP, SQLite либо PostgreSQL и локальными имитаторами API модели и Bot API. Результаты прежних изолированных прогонов #29 и #30 отмечены как исторические.

| Получатель | Сценарий | Ожидание | Фактический результат |
| --- | --- | --- | --- |
| FastMCP ФИС | `list_synthetic_ege_candidates(limit=1, offset=0)` | `candidates,limit,offset,total`; в записи только `candidate_id` | **`latest`**, HTTP и PostgreSQL: `candidates,limit,offset,total`, в записи `candidate_id,date_of_birth,full_name`. Расхождение. **`03cdee5-acceptance`**, HTTP и SQLite: те же верхнеуровневые поля, в записи только `candidate_id`. Пройдено. |
| FastMCP ФИС | `get_synthetic_ege_results(candidate_id="SYN-1001")` | `results[]` с полями `score,subject,year` | **`latest`**, HTTP и PostgreSQL: `candidate_id,date_of_birth,full_name,results`. **`03cdee5-acceptance`**, HTTP и SQLite: только `results`. В обеих средах поля оценки `score,subject,year`. Расхождение только у `latest`. |
| API модели | Web, поиск ЕГЭ | Поисковые ФИО и дата рождения на входе инструмента. В результате только предмет, год, балл | Локально, HTTP-перехват Hermes: `max_tokens, messages, model, stream, stream_options, tools`. Аргументы `date_of_birth, full_name`. До правки `matches[]` включали `candidate_id, full_name, date_of_birth, results`. После правки — `results[].{subject,year,score}`. Web вернул 200 и `role,content`. |
| FastMCP ФИС | Нет совпадения, одно совпадение, неоднозначность, список, чтение по ID | Минимум полей для каждого результата | Локально, клиент FastMCP на SQLite. Для 0 и 2 совпадений — `match_count, ambiguous`, без записей. Для 1 и чтения по ID — только `results[].{subject,year,score}`. Для списка — `total,limit,offset,candidates[].candidate_id`. Пройдено. |
| Модель, собственная БД | Web, сводка по двум баллам | Агрегаты без строк личности | Локально, модельный HTTP-перехват и `sql_query`: вход `sql`, выход `columns,limit,row_count,rows`, поля строки `n,mean`. Получено 2 и 85. Выбор SQL задан имитатором. |
| Собственная БД | Перенос Web и Telegram, отказ и повтор | 0 строк до подтверждения и после отказа, одна связанная пара после подтверждения, повтор без изменений | Локально, парный E2E и SQLite в каждом канале: 0 после неоднозначности и отказа, одна связанная пара после согласия, повтор без дублей. На исходной сборке подтверждение вызвало три запроса к имитатору модели и два SQL-вызова записи, на исправленной запросов к модели не было. В текущем парном E2E на PostgreSQL получены те же состояния строк. Поля `applicants.{id,full_name,date_of_birth}` и `ege_scores.{id,applicant_id,candidate_id,subject,year,score}`. |
| API модели | Фото с подписью, синтетические метки в PNG/JPEG | Подпись и очищенные пиксели, без метаданных | Локально штатный и парный E2E подтвердили подпись и `image_url.url` с PNG, JPEG, GIF и WebP из обоих каналов на HTTP-имитаторе, без тестовых меток PNG/EXIF. Pillow прочитал четыре валидных формата и отклонил повреждённый образец. |
| Web, Telegram, API модели | Повреждение, неверный Base64, необрезанное фото при поиске ЕГЭ | Отказ в чате, вложение не уходит Hermes/модели | В парном E2E исправленного кода Web при повреждении вернул 422 с `detail`, имитатор Bot API получил текст отказа, у имитатора модели 0 запросов по обоим каналам. Компонентный сценарий Base64 вернул 422. Штатный E2E прошёл отказ при необрезанном фото для поиска баллов. |
| Web | Текст и публичная ссылка, синтетическая метка в закрытом компоненте URL | `role,content`, публичный адрес остаётся, метка удалена | Локальный парный HTTP-перехват: обе версии вернули 200, публичный адрес сохранился, метка удалена в исправленном ответе. Синтетический телефон и закрытая часть URL также удалены из запроса модели. |
| Telegram Bot API | Текст и публичная ссылка, та же закрытая метка | `chat_id,text`, чистый адрес, предпросмотр отключён | Локальный парный перехват `sendMessage`: исходный запрос содержал `chat_id,text` и метку. Исправленный содержит `chat_id,text,link_preview_options.is_disabled=true`, метка удалена. Показ ссылки в настоящем клиенте и получение Bot API не наблюдались. |
| Hermes / история Web | Повторный ход после поиска, документы и ссылка | Минимизированный результат, сохранение нужного контекста | Локальный штатный E2E: HTTP 200 истории, `state.db` содержит роли `user,assistant,tool`, результат ФИС без полей личности, исходная метка метаданных фото отсутствует в артефактах профиля. Исторически #14 ФИО и дата рождения присутствовали в аргументах поиска, в проверенных строках отсутствовали телефон и закрытая метка URL. |
| Вспомогательный API Hermes | Заголовок и поиск истории | Передавать только нужный контекст по активному пути | Локально, исправленный профиль: 0 запросов заголовка. Поиск истории вернул 2 совпадения с синтетической меткой в результате. Поля результата `count,mode,query,results,sessions_searched,success`, записи включали `session_id,source,title,model,when,snippet`, идентификатор и роль сообщения, сообщения и соседний контекст, границы контекста. Отдельного вспомогательного HTTP-запроса для поиска не было. Исторически до правок заголовок передавал `messages,model,reasoning,temperature` и фрагмент первого обмена. |
| Вспомогательный API Hermes | Сжатие длинного диалога | Контекст, необходимый для сжатия, и рабочий следующий ход | Локально на `03cdee5`, перехват HTTP на `/compact`: отдельный запрос `messages,model,reasoning` содержал метку из синтетической истории. Контекст сократился с 32 до 18 сообщений, следующий обычный запрос прошёл. Фикстура метит историю целиком, поэтому прогон показывает передачу контекста и не проверяет фильтрацию конкретного закрытого поля при сжатии. |
| Модель / веб-провайдер | `vision_analyze` и `web_extract` отдельно от чат-вложений | Без лишних полей, штатная ошибка извлечения | В E2E `03cdee5 --auxiliary media` с имитатором модели оба инструмента зарегистрированы. `vision_analyze` вернул `content` с одним изображением, синтетическая метка метаданных дошла до имитатора в основном запросе модели. У `web_extract` вход `urls`, выход `error,success`: выбранный ddgs не поддерживает извлечение. В обоих случаях отдельных вспомогательных запросов модели не наблюдалось. Регистрация этих инструментов на действующем стенде неизвестна. |
| Контролируемый получатель файла | #29, файл в среде Hermes и штатные ответы | Текст проходит в обоих чатах, файл не доставлен | Исторический изолированный Compose #29: Web получил текст, имитатор Telegram получил `chat_id,text`. Прямая передача тестового файла отклонена, шлюз отверг маршрут загрузки, журнал получателя зафиксировал ноль обращений. В текущем повторе #29 пройдены компонентные тесты. Для повтора на Docker-стенде нужен согласованный получатель и журнал обращений. |
| MAI relay / тестовый провайдер модели | #29, область ключа и разрешённые маршруты | Ключ ограничен штатным адресатом и маршрутами | Исторически #29, HTTPS-имитатор: ключ добавлялся в шлюзе на разрешённом маршруте модели, сторонний маршрут не доходил до имитатора, перенаправление отклонено. Документ описывает `POST /v1/chat/completions`, `GET /v1/models` на MAI relay, отдельный MCP без ключа и фиксированные HTTPS GET к страницам МАИ из Backend. Область ключа у провайдера не подтверждена. |
| nginx и MCP | #30, HTTPS-чат, разрешённый клиент и внешний вход | Чат работает. Служебные HTTP-маршруты снаружи закрыты. MCP доступен штатному клиенту | Исторически #30 на `127.0.0.1:18444`: HTTPS 200, история с `Cache-Control: no-store`, MCP 404 через nginx и из сети web, штатный MCP внутри Backend работал. В текущем `latest` Web по HTTP вернул 200, а `/mcp` и `/mcp/` вернули 301 и 307. Штатные вызовы MCP на loopback Backend прошли. Внешний HTTPS и закрытие MCP из пользовательской сети на Docker-стенде не подтверждены. |
| PostgreSQL | #30, разрешённые подключения и внешний порт | Три рабочие роли подключаются к своим БД, внешний вход закрыт | Текущий повтор штатных проверок ролей #30 в отдельном pg16: три штатных входа приняты, шесть перекрёстных отклонены. ФИС читается, запись запрещена. В собственной БД DDL/DML прошли с откатом. Исторически из сети frontend изолированного Compose PostgreSQL был недоступен. У локального `latest` порт PostgreSQL не опубликован. Точка внешней проверки Docker-стенда не согласована. |

## Получатели, хранение и удаление

| Получатель | Поля и назначение | Свидетельство о хранении и удалении |
| --- | --- | --- |
| MAI relay и возможный вышестоящий провайдер | Предполагаемый по профилю адресат запроса модели. В локальном имитаторе наблюдались параметры модели и стриминга, сообщения с контекстом, очищенное изображение при наличии и схемы инструментов | Нет записи на стороне MAI relay или подтверждения вышестоящего адресата. Срок и порядок удаления запросов, результатов и журналов не подтверждены. Нужны оператор relay и документация провайдера. |
| Telegram | На входе обновление с идентификатором чата, текстом или подписью и идентификатором фото для получения файла. На выходе `chat_id,text,link_preview_options` для маршрутизации и отображения ответа. Наблюдался локальный перехват | Для тестового бота нет наблюдения получения, сроков хранения и удаления сообщений, фото или журналов. Источник подтверждения — оператор бота и применимые правила Telegram. |
| Официальные страницы и внешние веб-провайдеры | По #29 Backend передаёт фиксированный путь публичной страницы в GET и штатные заголовки клиента. У `web_extract` по #14 аргумент `urls`; успешное внешнее извлечение не наблюдалось | Журналы фактического получателя, сроки и удаление не подтверждены. |
| Контролируемый адресат файла | Предусмотренный синтетический файл и маркер только для проверки получения | Исторический счётчик #29 показал ноль. Для действующего стенда нужен журнал согласованного адресата и его правила удаления тестовых данных. |
| Локальные Hermes, Web и PostgreSQL | История и результаты инструментов служат продолжению диалога, БД агента хранит явно перенесённые поля, служебная БД хранит привязки сессий и контрольные точки Telegram | Временный локальный профиль создаёт сам скрипт. Сроки хранения, ротацию логов и удаление во внешнем развёртывании должен подтвердить оператор. |

## Воспроизведение

### Повторное локальное развёртывание

После первого прогона Docker Desktop стал доступен. Из уже имеющихся образов запущен отдельный проект `mai-acceptance-local` с новыми томами и настройками из `compose.acceptance.local.yml`. Web на `http://127.0.0.1:15173/` вернул 200, `/ready` Backend на порту 18000 вернул 200, через Web создана пустая ACP-сессия, история вернула 200 и пустой список. PostgreSQL не опубликован на хосте. Миграции прошли до `0014_drop_external_data`. В синтетическом реестре 10 участников, повторный импорт добавил 0 строк.

Образы по запущенным контейнерам: Backend `sha256:cb555285d2cd4bfd3a9a9c77a98971ef118799c1acc775b156470a7142b16920`, frontend `sha256:5713f3e9daa1873e13f9f84f6595c0da7fa270930460af428b8f9b33a5723a69`, PostgreSQL `sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`. `docker image inspect` показал RepoDigest с тем же хешем для каждого локального тега. На контейнерах нет метки ревизии, коммит образов не установлен. `SOUL.md` в подключённом томе `mai-acceptance-local_hermes_home` по пути `/root/.hermes/SOUL.md` имеет SHA-256 `12f1f41240c95c8a08aa85b5aa5737671748485ae0dc797c2d02eec3bdbdcd5c`.

Стенд использует шаблон `.env.example`, Bot API выключен, адрес модели указывает на локальный порт без сервиса. Этот запуск подтвердил старт стека, ACP и PostgreSQL, а ответ модели, Telegram и внешний HTTPS-периметр остаются вне его результатов.

```powershell
docker compose --project-name mai-acceptance-local --env-file .env.example -f docker-compose.yml -f compose.acceptance.local.yml up -d --no-build --pull never --wait --wait-timeout 120
docker exec mai-acceptance-local-backend-1 python -m app.synthetic_ege_registry /app/fixtures/synthetic_ege_registry.json
```

### Проверки передачи данных

Локально из корня репозитория, PowerShell, установленное проектное окружение с Hermes и доступ к loopback. При другом расположении окружения замените `$maiPython` на его интерпретатор. Нужна рабочая версия скрипта с `--compare-ref`, `--auxiliary` и `--postgres-port`. Использованный Git blob скрипта — `7fb39e23275c6a3a87a819117216c944cec97113`. Простая копия коммита `03cdee5` может иметь другую редакцию сценария. Скрипты используют синтетические фикстуры и временные каталоги.

```powershell
$maiPython = '.\backend\.venv\data-minimization\Scripts\python.exe'
& $maiPython -B scripts/verify_data_minimization.py e1c425e 277729d 7c8998a --decode-images --mcp --backend-tests
& $maiPython -B scripts/verify_hermes_e2e.py
& $maiPython -B scripts/verify_hermes_e2e.py --compare-ref 277729d
& $maiPython -B scripts/verify_hermes_e2e.py --compare-ref 03cdee5
foreach ($maiMode in @('title', 'history', 'media')) {
    & $maiPython -B scripts/verify_hermes_e2e.py --compare-ref 03cdee5 --auxiliary $maiMode
}
git diff --check
```

Штатный E2E, оба парных прогона и режимы `title`, `history`, `media` завершились с кодом 0. Режим `media` фиксирует фактические поля и наличие метки, поэтому успешный выход скрипта совместим с обнаруженным расхождением `vision_analyze`.

### Два MCP-вызова к Docker-образам

Следующий блок рассчитан на работающий синтетический Compose с Backend на порту 18000, проектное виртуальное окружение и ранее собранный образ `03cdee5-acceptance`. Тест печатает только имена полей. Для второго запуска контейнер использует собственный loopback и временную SQLite. Команды не подключают тома работающего чата.

```powershell
$maiPython = '.\backend\.venv\data-minimization\Scripts\python.exe'
$maiMcpProbe = @'
import asyncio
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import urlopen
from fastmcp import Client

async def probe(url):
    async with Client(url) as client:
        listed = (await client.call_tool(
            "list_synthetic_ege_candidates", {"limit": 1, "offset": 0}
        )).data
        assert listed["candidates"][0]["candidate_id"] == "SYN-1001"
        read = (await client.call_tool(
            "get_synthetic_ege_results", {"candidate_id": "SYN-1001"}
        )).data
        print("list_synthetic_ege_candidates", sorted(listed), sorted(listed["candidates"][0]))
        print("get_synthetic_ege_results", sorted(read), sorted(read["results"][0]))
        if sys.argv[1] == "isolated":
            assert set(listed) == {"candidates", "limit", "offset", "total"}
            assert set(listed["candidates"][0]) == {"candidate_id"}
            assert set(read) == {"results"}
            assert all(set(item) == {"score", "subject", "year"} for item in read["results"])

if sys.argv[1] == "isolated":
    from app.db import Base, FisSessionLocal, fis_engine
    from app.synthetic_ege_registry import _parse, load_fixture
    Base.metadata.create_all(fis_engine)
    candidates, scores = _parse(Path("fixtures/synthetic_ege_registry.json").read_bytes())
    with FisSessionLocal() as db:
        load_fixture(db, candidates, scores)
    fis_engine.dispose()
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                               "--host", "127.0.0.1", "--port", "8000"])
    try:
        for _ in range(40):
            if server.poll() is not None:
                raise RuntimeError("Backend exited before the health check")
            try:
                with urlopen("http://127.0.0.1:8000/health", timeout=1):
                    break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("Backend health check timed out")
        asyncio.run(probe("http://127.0.0.1:8000/mcp"))
    finally:
        server.terminate()
        server.wait(timeout=10)
else:
    asyncio.run(probe("http://127.0.0.1:18000/mcp"))
'@
$maiMcpProbe | & $maiPython -B - latest
$maiMcpProbe | docker run --rm -i --network none --read-only --tmpfs /tmp:rw,nosuid,nodev `
    --env APP_ENV=development --env DATABASE_URL=sqlite:////tmp/mcp.db --env TELEGRAM_BOT_TOKEN= `
    --entrypoint python mai-agent-backend:03cdee5-acceptance - isolated
```

Если тег `03cdee5-acceptance` недоступен на Docker Engine коллеги, альтернативный повтор из архива Git — парный E2E выше. Он проверяет эти же MCP-инструменты в исходниках, без сравнения с Image ID.

Для повторной сборки с тем же базовым образом нужен локальный `mai-agent-backend:latest` с указанным ниже ID. Команда проверяет ID перед использованием тега и собирает только отдельный тег. ID новой сборки сравнивайте по выводу `docker image inspect`: метаданные разных сборок могут отличаться.

```powershell
@'
import io
import subprocess
import sys
import tarfile

ref = "03cdee5aa92c0adb67108375c4a42180bbc519b4"
base = "mai-agent-backend:latest"
base_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", base], text=True).strip()
assert base_id == "sha256:cb555285d2cd4bfd3a9a9c77a98971ef118799c1acc775b156470a7142b16920"
archive = subprocess.check_output(["git", "archive", f"{ref}:backend"])
recipe = f"""FROM {base}
WORKDIR /opt/mai-backend
ENV HERMES_HOME=/opt/mai-hermes PYTHONDONTWRITEBYTECODE=1
COPY app ./app
COPY alembic ./alembic
COPY fixtures ./fixtures
COPY alembic.ini pyproject.toml ./
COPY hermes-profile /opt/mai-hermes
RUN python -m pip check
""".encode()
context = io.BytesIO()
with tarfile.open(fileobj=io.BytesIO(archive)) as source, tarfile.open(fileobj=context, mode="w") as target:
    for entry in source:
        target.addfile(entry, source.extractfile(entry) if entry.isfile() else None)
    entry = tarfile.TarInfo("Dockerfile.acceptance")
    entry.size = len(recipe)
    target.addfile(entry, io.BytesIO(recipe))
sys.exit(subprocess.run(["docker", "build", "--network", "none", "--file", "Dockerfile.acceptance",
    "--tag", "mai-agent-backend:03cdee5-acceptance",
    "--label", f"org.opencontainers.image.revision={ref}", "-"], input=context.getvalue()).returncode)
'@ | python -B -
docker image inspect --format '{{.Id}}' mai-agent-backend:03cdee5-acceptance
```

### Изолированные протоколы #29 и #30

В локальной копии `7d7c91e` запустите `python -B tests/run_hermes_isolation.py` из корня с Python-окружением Backend и Docker Engine, где разрешены сборка образов и очистка одноразовых ресурсов. Скрипт сам поднимает имитаторы и контролируемого получателя. Протокол — `git show 7d7c91e:docs/HERMES_EGRESS.md`. Для PostgreSQL-повтора #14 используйте команды [отчёта #14](../data-minimization-verification.md), где задана отдельная БД и указаны параметры штатной фикстуры. Для #30 используйте `git show 607ac76:docs/EXTERNAL_PERIMETER.md` с командами внешнего профиля и `scripts/check_external_database_roles.py`. Команды запуска профилей предназначены для отдельного проекта с синтетическими данными.

При наличии внешнего развёртывания оператор с правом чтения метаданных контейнеров фиксирует версию из реестра развёртывания и сопоставляет её с запущенными контейнерами. Примеры для Docker из PowerShell, без вывода переменных окружения целиком:

```powershell
docker inspect --format '{{.Name}} {{.Image}} {{index .Config.Labels `org.opencontainers.image.revision`}} {{json .NetworkSettings.Ports}}' '<CONTAINER>'
docker image inspect --format '{{.Id}} {{json .RepoDigests}} {{index .Config.Labels `org.opencontainers.image.revision`}}' '<IMAGE_ID>'
docker inspect --format '{{range .Mounts}}{{println .Type .Name .Destination .RW}}{{end}}' '<HERMES_CONTAINER>'
docker exec '<HERMES_CONTAINER>' sh -c 'readlink -f "$1"; sha256sum "$1"' sh '<PROCESS_EFFECTIVE_SOUL_PATH>'
python -B -c "import hashlib,subprocess,sys; print(hashlib.sha256(subprocess.check_output(['git','show',sys.argv[1]+':backend/hermes-profile/SOUL.md'])).hexdigest())" '<DEPLOYED_COMMIT>'
```

Эффективный путь берётся из параметров запуска ACP и его разрешённого окружения. Для хеша файла в исходном образе оператор использует утверждённый способ чтения файла образа по тому же Image ID без подключения сохранённого тома. OCI-метка может отсутствовать, тогда связь коммита и образа подтверждается журналом сборки.

В текущей приёмке проверялся HTTP-маршрут самого Docker-стенда. Исторический сценарий с TLS и разделением Docker-сетей описан в протоколе #30.

## Сбои и оставшиеся проверки Docker-стенда

- Старый компонентный извлекатель на `03cdee5` останавливается на `NameError: _lookup_scores`. Исправленный реестр проверен через FastMCP и штатные тесты. На трёх исходных SHA компонентный прогон завершён успешно. Backend — 68 тестов прошли, 5 предупреждений зависимостей.
- Повтор подтверждения в исходном парном сценарии обращается к модели и доходит до SQL. Уникальный ключ SQLite блокирует повтор вставки `applicants.id`, строки сохраняются без изменений. После правок повтор останавливается до обращения к модели. На исходной версии во время этих ошибок были сообщения ACP о разборе JSON-RPC.
- **Дефект воспроизведён.** При `vision_analyze` на `03cdee5` PNG из временной среды Hermes содержит синтетический комментарий. Ожидание — имитатор модели получает изображение без закрытой метки. Фактически метка присутствует в изображении основного запроса. Очистку чат-вложений проверяли отдельным сценарием. Для проверки применимости дефекта к стенду нужны эффективный список инструментов и наблюдение запроса модели.
- Для проверки #29 нужны развёрнутый профиль, маршрут согласованного получателя и его журнал, разрешения инструментов на стенде и сведения оператора relay о ключе. Полный локальный повтор `tests/run_hermes_isolation.py` требует сборки отдельных образов Hermes, egress, Backend и frontend с загрузкой зависимостей. Повтор ограничен тестами шлюза и чтения страниц. Штатные возможности исторического профиля #29 — `memory, session_search, todo` и инструменты MCP MAI. Терминал, файловые операции, произвольный веб-доступ и исполнение кода исключены в описанном изолированном профиле.
- По #30 в текущем Compose проверены HTTP-доступ к чату, маршруты nginx и отсутствие опубликованного порта PostgreSQL. Локальный nginx проксирует MCP-маршрут и возвращает перенаправления. Изолированный профиль #30 с закрытием MCP проверен ранее по протоколу PR #34.
- Для #14 на действующем стенде нужны синтетические Web/Telegram-сессии, обезличенный наблюдаемый запрос relay и Bot API, эффективные вызовы вспомогательных моделей и доступ оператора к проверке состояния реестра до согласия, после согласия и отказа. Сроки хранения и удаление требуют отдельного подтверждения адресатами.

Для завершения функциональных сценариев #18 на Docker-стенде нужен согласованный исправленный образ с эффективным профилем для всех каналов. По #14 открыты получение запросов реальными relay и Bot API. По #29 открыты повтор с контролируемым получателем файла, журнал входящих запросов и область действия ключа у провайдера. По #30 остаётся расхождение между маршрутизацией MCP в текущем Docker Compose и профилем #30. Отдельный HTTPS-адрес для текущей сдачи не требуется. Сроки хранения и удаление у внешних получателей остаются неподтверждёнными.

**Вопрос коллеге.** С кем согласовать оставшиеся проверки Telegram, relay и контролируемого получателя файла на Docker-стенде?
