# Карта движения персональных данных MAI-Agent

Проверенная сборка — `e1c425e0e0d0014153de9c8bc419c2426bc049ec`. Стенд развёрнут локально через Docker Compose. Все сведения об абитуриентах в проверке синтетические.

## Сценарии

- Web. Запрос о баллах Алексея Ивановича Иванова, дата рождения `2008-03-14`. В журнале Backend зафиксирован `POST …/messages` со статусом `200`. В чате показаны `SYN-1001` и три результата ЕГЭ.
- Telegram. Запрос о баллах Марии Ивановны Ивановой с той же датой рождения. В журнале Backend видны приём обновления, обращение к Hermes и завершение отправки. В чате показаны `SYN-1002` и три результата ЕГЭ.

В обоих диалогах Hermes вызвал MCP-поиск по синтетической ФИС. В SQLite сохранились вызовы и результаты инструмента. Подтверждение баллов не отправлялось. После проверки в рабочих таблицах `applicants` и `ege_scores` было по нулю строк.

## Таблица переходов

| Поле | Источник | Получатель | Назначение | Хранилище | Чем подтверждено |
| --- | --- | --- | --- | --- | --- |
| `content` в Web | Тело запроса Web | Backend → Hermes | Передать текст запроса | История Hermes и кэш Backend. Web-обработчик явно не пишет текст в журнал | Стенд — HTTP 200 и ответ чата. Код — [Web-обработчик] и [ACP] |
| `message.text` в Telegram | Обновление Telegram | Backend → Hermes | Передать текст запроса | История Hermes и кэш Backend. Первые 120 символов пишет Backend | Стенд — чат и журнал. Код — [приём Telegram] |
| `message.chat.id`, `session_id`, `hermes_session_id` | Telegram, Backend и Hermes | Backend, служебная БД, Hermes | Связать чат с историей и доставить ответ. В запрос ACP передаётся идентификатор сессии Hermes | Привязка в `agent_sessions`. ID чата виден в журнале Telegram, UUID Web — в пути запроса | Стенд — журналы и история. Код — [модель сессии], [приём Telegram] и [ACP] |
| `id`, `hermes_session_id` | JSON-ответ Backend на создание сессии | Backend → `createChatSession()` в Web → `localStorage` | Связать браузер с диалогом и запомнить активную сессию | При первом сохранении весь объект ответа, включая оба поля, попадает в `mai-agent.web-sessions`. Активный `id` хранится отдельно в `mai-agent.active-session`. При чтении списка Web заново собирает объекты без `hermes_session_id` | Код — [ответ при создании сессии], [создание сессии в Web], [сохранение в браузере] и [ключи localStorage]. На стенде содержимое `localStorage` отдельно не проверялось |
| `full_name`, `date_of_birth` | Текст запроса | Hermes → MCP `search_synthetic_ege_results` | Передать оба аргумента обработчику поиска | Hermes хранит вызов инструмента в `state.db`. В MCP-обработчике нет явной записи аргументов в журнал | Стенд — имя инструмента в истории. Код — [вход MCP] |
| `date_of_birth` | Аргумент вызова MCP | MCP → PostgreSQL `mai_fis_gia` | Отобрать кандидатов по точной дате рождения. Условие SQL этого этапа использует только дату | Записи читаются из `synthetic_ege_candidates` | Код — [отбор по дате] |
| Введённое `full_name` и `full_name` отобранных записей | Аргумент MCP и кандидаты из PostgreSQL | Строки кандидатов → Python в Backend | Сравнить ФИО после нормализации регистра и пробелов. Для трёх частей имени проверяется и другой порядок | Отобранные записи обрабатываются в памяти. Поиск не изменяет таблицу | Код — [нормализация ФИО] и [сравнение в Python] |
| `match_count`, `ambiguous`, `matches[].candidate_id`, `full_name`, `date_of_birth`, `results[].subject`, `year`, `score` | Синтетическая ФИС и обработчик поиска | MCP → Hermes | Вернуть найденные записи и действительные баллы | Исходные данные находятся в ФИС. Результат инструмента сохраняется в `state.db` | Стенд — в строках роли `tool` видны `SYN-1001` и `SYN-1002`. Код — [формирование результата MCP] |
| Текст запроса и результат инструмента в `messages` | Контекст Hermes | Hermes → модель через MAI relay | Передать контекст для формирования ответа | История Hermes хранит реплики и результаты. Порядок хранения у провайдера не проверялся | Код и конфигурация — [профиль Hermes] и [Docker Compose]. Тело фактического HTTP-запроса к модели на стенде не проверялось |
| `sql`, `applicants.id`, `ege_scores.applicant_id`, `ege_scores.candidate_id` | Hermes при вызове `sql_query` | MCP → `mai_agent` | Записать подтверждённые баллы и связать их с рабочей записью | `applicants` и `ege_scores`. После двух проверок обе таблицы пусты | Стенд — счётчики таблиц. Код — [SQL-инструмент] и [правило подтверждения] |
| Web `role` и `content`, Telegram `sendMessage.text` | Финальный ответ Hermes | Hermes → Backend → исходный чат | Вернуть сформулированный ответ | История Hermes и кэш Backend. В журнале успешного ответа Telegram есть время и длина | Стенд — ФИО, дата рождения, идентификатор кандидата и баллы видны в ответах обоих чатов. Код — [Web-обработчик] и [отправка Telegram] |
| Сведения, выбранные Hermes для долговременной памяти | Hermes при использовании инструмента памяти | Файл `MEMORY.md` | Сохранить сведения для последующих сессий | `MEMORY.md` в томе `hermes_home`. История сообщений и вызовов хранится отдельно, в `state.db` | Код — [описание памяти], [инструменты Hermes] и [том Hermes]. Запись в `MEMORY.md` в двух сценариях не проверялась |

## Какие поля идентифицируют абитуриента

Одна дата `2008-03-14` соответствует двум записям. ФИО вместе с датой выделили по одной записи в каждом сценарии. `candidate_id` однозначно указывает на запись ФИС. Идентификаторы чата и сессии связывают чат с историей, в которой может быть указано ФИО. Совпадение в реестре само по себе не подтверждает личность отправителя.

[Web-обработчик]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/routers/chat.py#L106-L146
[ACP]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/hermes_client.py#L289-L335
[приём Telegram]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/telegram_service.py#L204-L248
[отправка Telegram]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/telegram_service.py#L327-L378
[модель сессии]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/models.py#L31-L56
[SQL-инструмент]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L226-L290
[правило подтверждения]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/hermes-profile/SOUL.md#L103-L121
[профиль Hermes]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/hermes-profile/config.yaml#L13-L31
[Docker Compose]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/docker-compose.yml#L34-L40
[ответ при создании сессии]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/routers/chat.py#L50-L85
[создание сессии в Web]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/frontend/src/api.ts#L63-L67
[сохранение в браузере]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/frontend/src/App.tsx#L71-L103
[ключи localStorage]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/frontend/src/App.tsx#L18-L47
[вход MCP]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L101-L117
[отбор по дате]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L59-L67
[нормализация ФИО]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L41-L49
[сравнение в Python]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L68-L72
[формирование результата MCP]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L73-L98
[описание памяти]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/AGENTS.md#L13-L19
[инструменты Hermes]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/hermes-profile/config.yaml#L51-L64
[том Hermes]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/docker-compose.yml#L57-L61
