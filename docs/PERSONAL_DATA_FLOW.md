# Карта движения персональных данных MAI-Agent

Стенд развёрнут локально через Docker Compose. Все сведения об абитуриентах в проверке синтетические.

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
| `full_name`, `date_of_birth` | Текст запроса | Hermes → MCP → `mai_fis_gia` | Найти запись по ФИО и дате рождения | Поля хранятся в ФИС. Аргументы вызова могут сохраняться в истории Hermes | Стенд — вызов поиска в истории. Код — [поиск в MCP] |
| `candidate_id`, `full_name`, `date_of_birth`, `results[].subject`, `year`, `score` | Синтетическая ФИС | MCP → Hermes → модель → чат | Связать найденную запись с баллами и сформировать ответ | ФИС и результат инструмента в `state.db`. Показанные сведения входят в текст ответа | Стенд — истории Hermes и ответы чатов. Код — [поиск в MCP] |
| `messages[].content`, результат инструмента | Hermes | Модель через MAI relay | Сформировать ответ с учётом запроса и результатов поиска | Реплики и результаты сохраняются в Hermes. Хранение на стороне relay не проверялось | Код — [профиль Hermes] и [Docker Compose]. Тело запроса к модели на стенде не перехватывалось |
| `sql`, `applicants.id`, `ege_scores.applicant_id`, `ege_scores.candidate_id` | Hermes при вызове `sql_query` | MCP → `mai_agent` | Записать подтверждённые баллы и связать их с рабочей записью | `applicants` и `ege_scores`. После двух проверок обе таблицы пусты | Стенд — счётчики таблиц. Код — [SQL-инструмент] и [правило подтверждения] |
| `role`, `content`, `sendMessage.text` | Ответ Hermes | Backend → Web или Telegram | Вернуть ответ в исходный чат | История Hermes и кэш Backend. В журнале успешного ответа Telegram видны время и длина | Стенд — оба ответа и журнал Telegram. Код — [Web-обработчик] и [отправка Telegram] |

## Какие поля идентифицируют абитуриента

Одна дата `2008-03-14` соответствует двум записям. ФИО вместе с датой выделили по одной записи в каждом сценарии. `candidate_id` однозначно указывает на запись ФИС. Идентификаторы чата и сессии связывают чат с историей, в которой может быть указано ФИО. Совпадение в реестре само по себе не подтверждает личность отправителя.

[Web-обработчик]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/routers/chat.py#L106-L146
[ACP]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/hermes_client.py#L289-L335
[приём Telegram]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/telegram_service.py#L204-L248
[отправка Telegram]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/telegram_service.py#L327-L378
[модель сессии]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/models.py#L31-L56
[поиск в MCP]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L41-L117
[SQL-инструмент]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/app/mcp_tools.py#L226-L290
[правило подтверждения]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/hermes-profile/SOUL.md#L103-L121
[профиль Hermes]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/backend/hermes-profile/config.yaml#L13-L31
[Docker Compose]: https://github.com/Monyzik/MAI-Agent/blob/e1c425e0e0d0014153de9c8bc419c2426bc049ec/docker-compose.yml#L34-L40