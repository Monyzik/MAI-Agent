# Повтор живого аудита журналов

Нужны Docker Compose с поддержкой !override, Python 3, выделенный
Telegram-бот и тестовая модель. Используйте одноразовые тестовые
учётные данные. На исходной ревизии токен может появиться в локальном
журнале Docker. Сводки формируются без строк журналов и тел ответов.

## Изолированные снимки

Запустите из итогового checkout в Bash. При необходимости смените
loopback-порты до запуска. Для итогового прогона создайте новый каталог
и новое имя проекта этой же командой.

~~~bash
umask 077
repo=$(git rev-parse --show-toplevel)
audit=$(mktemp -d)
run_id=$(basename "$audit" | tr '[:upper:].' '[:lower:]-')
baseline_ref=e1c425e0e0d0014153de9c8bc419c2426bc049ec
protected_ref=$(git rev-parse "${AUDIT_PROTECTED_REF:-HEAD}")
mkdir "$audit/baseline" "$audit/protected"
git archive "$baseline_ref" | tar -xf - -C "$audit/baseline"
git archive "$protected_ref" | tar -xf - -C "$audit/protected"
python3 -c 'import secrets; print("POSTGRES_PASSWORD=" + secrets.token_hex(24))' > "$audit/audit.env"
chmod 600 "$audit/audit.env"

for mode in baseline protected; do
  port=18371
  if [[ $mode == protected ]]; then port=18372; fi
  cat > "$audit/$mode/audit.compose.yml" <<YAML
x-audit-logging: &audit-logging
  driver: local
  options:
    max-size: "10m"
    max-file: "2"
services:
  postgres:
    ports: !reset []
    logging: *audit-logging
  backend:
    ports: !reset []
    logging: *audit-logging
  frontend:
    ports: !override ["127.0.0.1:$port:80"]
    logging: *audit-logging
YAML
done

baseline=(env -i "PATH=$PATH" "HOME=$HOME" docker compose --env-file "$audit/audit.env"
  -p "$run_id-baseline" -f "$audit/baseline/docker-compose.yml" -f "$audit/baseline/audit.compose.yml")
protected=(env -i "PATH=$PATH" "HOME=$HOME" docker compose --env-file "$audit/audit.env"
  -p "$run_id-protected" -f "$audit/protected/docker-compose.yml" -f "$audit/protected/audit.compose.yml")
~~~

В закрытом audit.env задайте TELEGRAM_BOT_TOKEN и LLM_API_KEY тестовыми
значениями. При необходимости задайте LLM_BASE_URL, HERMES_MODEL и
AI_API_CA_BUNDLE. Следующая проверка эффективной конфигурации не выводит
её значения. Для процессов вне Docker также нужен отдельный тестовый
токен. При получении 409 найдите конкурирующий polling до продолжения.

~~~bash
preflight() {
python3 - "$@" <<'PY'
import json
import socket
import subprocess
import sys

port, *command = sys.argv[1:]
cfg = json.loads(subprocess.check_output([*command, "config", "--format", "json"]))
services = cfg["services"]
assert set(services) == {"backend", "frontend", "postgres"}
assert not services["postgres"].get("ports") and not services["backend"].get("ports")
published, = services["frontend"]["ports"]
assert published["host_ip"] == "127.0.0.1" and int(published["published"]) == int(port)
for kind in ("volumes", "networks"):
    for item in cfg[kind].values():
        assert not item.get("external") and item["name"].startswith(cfg["name"] + "_")
env = services["backend"]["environment"]
assert env["ACP_TRANSPORT"] == "stdio"
assert env["MCP_PUBLIC_URL"] == "http://backend:8000/mcp"
token = env["TELEGRAM_BOT_TOKEN"]
assert token and env["LLM_API_KEY"]
containers = subprocess.check_output(["docker", "ps", "-q"], text=True).split()
if containers:
    running = json.loads(subprocess.check_output(["docker", "inspect", *containers]))
    assert all("TELEGRAM_BOT_TOKEN=" + token not in (c["Config"]["Env"] or []) for c in running)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", int(port)))
print("Audit isolation verified")
PY
}
preflight 18371 "${baseline[@]}"
"${baseline[@]}" up -d --build --wait > "$audit/baseline-start.log" 2>&1
~~~

## Одинаковые сообщения Telegram

Подготовьте файлы один раз.

~~~bash
python3 - "$repo" "$audit" <<'PY'
import pathlib
import runpy
import sys

repo, audit = map(pathlib.Path, sys.argv[1:])
fixture = runpy.run_path(str(repo / "scripts/e2e_minimal_agent.py"))
(audit / "telegram-audit.png").write_bytes(fixture["make_png"]())
(audit / "telegram-audit.txt").write_text("Synthetic Telegram document fixture.\n")
PY
~~~

Отправьте в выделенный чат /new, затем по одному следующие элементы.
Дождитесь ответа перед следующим сообщением и запишите только его исход.

1. Ответь ровно OK. Синтетическая метка для аудита: MAI_SYM_TEXT_01.
2. telegram-audit.png как фото с подписью «Назови цвет круга одним словом. Синтетическая метка: MAI_SYM_PHOTO_01.»
3. telegram-audit.txt как документ.

Перед сообщением фиксируйте время и сразу после ответа снимайте сводку.
Повторите шаги с неизменными текстом, подписью и файлами на защищённом
проекте. Два polling с одним токеном одновременно запускать нельзя.

~~~bash
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
# Здесь оператор отправляет один элемент и фиксирует исход.
python3 "$repo/scripts/collect_live_logging.py" --since "$start" -- "${baseline[@]}"

# После всей исходной серии и сбора результатов.
"${baseline[@]}" stop
preflight 18372 "${protected[@]}"
"${protected[@]}" up -d --build --wait > "$audit/protected-start.log" 2>&1
# Для каждого элемента защищённой серии задайте новый start.
python3 "$repo/scripts/collect_live_logging.py" --since "$start" -- "${protected[@]}"
~~~

## Сбой Telegram API внутри обработки сообщения

Override только для тестового проекта подменяет file_id одной
синтетической фотографии. Сам вызов getFile, HTTP-ответ Telegram,
отправка ответа и контрольная точка остаются в рабочем пути.

~~~bash
cat > "$audit/protected/telegram-fault.compose.yml" <<'YAML'
services:
  backend:
    environment:
      MAI_ISOLATED_TELEGRAM_AUDIT: "1"
    volumes:
      - type: bind
        source: ${MAI_TELEGRAM_FAULT_FILE:?set audit script path}
        target: /audit/live_telegram_fault.py
        read_only: true
    command: ["sh", "-c", "python -m app.init_databases && alembic upgrade head && exec python -c \"import runpy; runpy.run_path('/audit/live_telegram_fault.py', run_name='__main__')\""]
YAML
printf 'MAI_TELEGRAM_FAULT_FILE=%s\n' "$repo/scripts/live_telegram_fault.py" >> "$audit/audit.env"
tg_fault=("${protected[@]}" -f "$audit/protected/telegram-fault.compose.yml")
"${tg_fault[@]}" up -d --wait --no-deps --no-build backend > "$audit/telegram-fault-start.log" 2>&1
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
~~~

Отправьте фото с подписью MAI_AUDIT_GETFILE_400 и следом документ.
Ожидаются безопасное сообщение о невозможности получить фото,
диагностика photo_download_failed с HTTP 400 и обработка следующего
документа. Снимите сводку и верните штатный запуск.

~~~bash
python3 "$repo/scripts/collect_live_logging.py" --since "$start" -- "${tg_fault[@]}"
"${protected[@]}" up -d --wait --no-deps --no-build backend > "$audit/telegram-fault-reset.log" 2>&1
~~~

## Web, ACP, MCP и PostgreSQL

Повторите команды на обеих сборках с соответствующим массивом и портом.
В Web-пробу входят штатный запрос, неверный ввод и отказ в типе
изображения. MCP-проба вызывает Client(mcp) в реальном Backend с
PostgreSQL. Положительная проверка готовности БД запускается на
защищённой сборке с тестовыми зависимостями Backend.

~~~bash
python3 "$repo/scripts/live_web_logging.py" --url http://127.0.0.1:18372 -- "${protected[@]}"
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
"${protected[@]}" exec -T backend python - < "$repo/scripts/live_mcp_logging.py"
python3 "$repo/scripts/collect_live_logging.py" --since "$start" -- "${protected[@]}"
MAI_LOG_AUDIT_COMPOSE=$(printf '%q ' "${protected[@]}") python3 -m pytest --noconftest -q "$repo/tests/test_postgres_logging.py"
~~~

В отдельном окне выключите polling и направьте модель на закрытый
локальный порт. Запишите фактический HTTP-код даже при несовпадении с
ожидаемым 503. Затем остановите только Backend этого проекта для пробы
ошибки upstream. Статус nginx может быть 502 или 504 в зависимости от
поведения сети. Error-событие защищённого маршрута может отсутствовать.

~~~bash
cat > "$audit/protected/model-fault.compose.yml" <<'YAML'
services:
  backend:
    environment:
      TELEGRAM_BOT_TOKEN: ""
      HERMES_BASE_URL: http://127.0.0.1:9/v1
      LLM_BASE_URL: http://127.0.0.1:9/v1
      ACP_PROMPT_TIMEOUT_SECONDS: "60"
YAML
model_fault=("${protected[@]}" -f "$audit/protected/model-fault.compose.yml")
"${model_fault[@]}" up -d --wait --no-deps --no-build backend > "$audit/model-fault-start.log" 2>&1
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
python3 "$repo/scripts/live_web_logging.py" --failure model --url http://127.0.0.1:18372 -- "${model_fault[@]}"
python3 "$repo/scripts/collect_live_logging.py" --since "$start" -- "${model_fault[@]}"
"${model_fault[@]}" stop backend
python3 "$repo/scripts/live_web_logging.py" --failure proxy --url http://127.0.0.1:18372 -- "${model_fault[@]}"
~~~

При итоговом приёмочном прогоне фиксируйте ревизии, команды, статусы,
наличие ожидаемого события и категории совпадений. Пустое окно или
недоступный источник укажите отдельно. Для Telegram таймаут и успешный
ответ считайте отдельными сценариями. Из материалов сдачи исключите
вывод Compose config, сырые журналы, профиль Hermes, содержимое ответов
и audit.env. Проверьте перечень публикуемых файлов командами
git diff --name-status origin/main...HEAD и git diff --check
origin/main...HEAD, а также сверкой с тестовыми значениями в закрытом
окружении. После сохранения сводок остановите проекты.

~~~bash
"${baseline[@]}" stop
"${protected[@]}" stop
~~~
