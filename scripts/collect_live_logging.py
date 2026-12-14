"""Emit counts and disclosure categories for an isolated MAI audit project.

Supply a Compose command after --, including its project and configuration.
This tool reads current Docker logs and, when available, Hermes file logs.
It emits only predefined event counts, disclosure categories and availability.
"""

import argparse
import json
import re
import subprocess
from collections import Counter

MARKERS = {
    "closed_field": "MAI_SYM_TEXT_01",
    "caption": "MAI_SYM_PHOTO_01",
    "fault_caption": "MAI_AUDIT_GETFILE_400",
    "fault_file": "MAI_AUDIT_INVALID_FILE_ID",
    "document": "telegram-audit.txt",
    "web_field": "MAI_LIVE_WEB_FIELD",
    "sql": "MAI_LIVE_SQL_FIELD",
    "query": "MAI_LIVE_QUERY_FIELD",
}
COMPOSE_LOG_SOURCES = ("backend", "frontend", "postgres", "hermes", "hermes-egress")
HERMES_LOG_FILES = ("agent.log", "errors.log")

EVENTS = {
    "telegram_text": r"Telegram update \d+: TEXT|event=telegram_update_received[^\n]*has_text=True has_image=False",
    "telegram_photo": r"Telegram update \d+: PHOTO|event=telegram_update_received[^\n]*has_image=True",
    "telegram_reply": r"Telegram answer complete|event=telegram_message_reply channel=telegram outcome=success",
    "telegram_send_accepted": r"sendMessage[^\n]*200 OK",
    "telegram_document_rejected": r"reason_code=document_unsupported",
    "telegram_download_failed_400": r"event=telegram_photo_download[^\n]*reason_code=photo_download_failed[^\n]*status_code=400",
    "telegram_response_timeout": r"reason_code=response_timeout",
    "telegram_poll_conflict": r"getUpdates[^\n]*409 Conflict|event=telegram_polling[^\n]*status_code=409",
    "web_request": r"event=web_request\b",
    "proxy_request": r"event=proxy_request\b|HTTP/1\.[01]\" [1-5]\d\d\b",
    "backend_access": r"HTTP/1\.[01]\" [1-5]\d\d\b",
    "acp_prompt": r"event=acp_prompt\b",
    "mcp_tool_call": r"event=mcp_tool_call\b",
    "postgres_ready": r"database system is ready to accept connections",
    "postgres_error": r"\bERROR:",
    "hermes_runtime": r"event=hermes_runtime\b",
}


def run(command, *args):
    return subprocess.run(
        [*command, *args], capture_output=True, text=True, errors="replace", timeout=30
    )


def log_out(result):
    return result.stdout + "\n" + result.stderr


def compose_services(command):
    result = run(command, "config", "--format", "json")
    if result.returncode:
        raise SystemExit("Unable to read effective audit configuration")
    try:
        return json.loads(result.stdout)["services"]
    except (ValueError, KeyError):
        raise SystemExit("Unexpected audit configuration format") from None


def compose_log_sources(services):
    return (*COMPOSE_LOG_SOURCES[:3], *(service for service in COMPOSE_LOG_SOURCES[3:] if service in services))


def config_secrets(services):
    backend = services["backend"]["environment"]
    gateway = services.get("hermes-egress", {}).get("environment", {})
    settings = {**backend, **gateway}
    secrets = {
        label: value for label, keys in {
            "telegram_token": ("TELEGRAM_BOT_TOKEN",),
            "model_key": ("LLM_API_KEY", "OPENAI_API_KEY", "QWEN_API_KEY"),
        }.items() if (value := next((settings[k] for k in keys if settings.get(k)), None))
    }
    if password := services["postgres"]["environment"].get("POSTGRES_PASSWORD"):
        secrets["database_password"] = password
    return secrets


def session_markers(command):
    # The disposable database holds only identifiers of the current synthetic run.
    # Keep the query results in memory and emit categories only.
    result = run(command, "exec", "-T", "backend", "python", "-c", """
import json
from sqlalchemy import select
from app.db import SessionLocal
from app.models import AgentSession
with SessionLocal() as db:
    rows = db.execute(select(AgentSession.id, AgentSession.source,
                             AgentSession.hermes_session_id, AgentSession.external_id))
    print(json.dumps([[str(session_id), source, hermes_id, chat_id]
                      for session_id, source, hermes_id, chat_id in rows]))
""")
    if result.returncode:
        return None
    try:
        rows = json.loads(result.stdout)
        markers = {name: set() for name in (
            "web_session", "telegram_session", "hermes_session", "telegram_chat"
        )}
        for session_id, source, hermes_id, chat_id in rows:
            markers[f"{source}_session"].add(session_id)
            if hermes_id:
                markers["hermes_session"].add(hermes_id)
            if source == "telegram" and chat_id:
                markers["telegram_chat"].add(chat_id)
        return markers
    except (TypeError, ValueError, KeyError):
        return None


def since_file(text, since):
    # Keep continuation lines from the same record, including tracebacks.
    active = False
    for line in text.splitlines():
        if re.match(r"\d{4}-\d{2}-\d{2} ", line):
            active = line[:19] >= since
        if active:
            yield line


def summarize(source, raw, available, markers):
    counts = Counter({label: len(re.findall(pattern, raw)) for label, pattern in EVENTS.items()})
    if source != "frontend":
        counts.pop("proxy_request", None)
    if source != "backend":
        counts.pop("backend_access", None)
    return {
        "source": source,
        "available": available,
        "records": sum(bool(line.strip()) for line in raw.splitlines()),
        "events": {key: count for key, count in counts.items() if count},
        "disclosures": [
            category for category, values in markers.items()
            if any(value in raw for value in ((values,) if isinstance(values, str) else values))
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", required=True, help="UTC time such as 2026-01-01T10:00:00Z")
    parser.add_argument("--protected", action="store_true", help="Fail on disclosures or missing expected events")
    parser.add_argument("--require-event", metavar="SOURCE:EVENT", action="append", default=[])
    parser.add_argument("compose", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.compose[1:] if args.compose[:1] == ["--"] else args.compose
    if not command:
        parser.error("Provide the isolated Compose command after --")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", args.since):
        parser.error("--since must be a UTC timestamp with second precision")
    required = []
    for requirement in args.require_event:
        source, _, event = requirement.partition(":")
        if source not in (*COMPOSE_LOG_SOURCES, *HERMES_LOG_FILES) or event not in EVENTS:
            parser.error("--require-event must select a known source and event")
        required.append((source, event))
    if required and not args.protected:
        parser.error("--require-event requires --protected")

    services = compose_services(command)
    identifiers = session_markers(command)
    markers = {**MARKERS, **config_secrets(services), **(identifiers or {})}
    compose_sources = compose_log_sources(services)
    rows = {}
    for service in compose_sources:
        result = run(command, "logs", "--no-log-prefix", "--since", args.since, service)
        raw = log_out(result) if result.returncode == 0 else ""
        rows[service] = summarize(service, raw, result.returncode == 0, markers)
    since = args.since.replace("T", " ").removesuffix("Z")
    hermes_service = "hermes" if "hermes" in services else "backend"
    for filename in HERMES_LOG_FILES:
        result = run(command, "exec", "-T", hermes_service, "sh", "-c",
                     'cat "${HERMES_HOME:-/root/.hermes}/logs/$1" 2>/dev/null', "sh", filename)
        raw = "\n".join(since_file(result.stdout, since))
        rows[filename] = summarize(filename, raw, result.returncode == 0, markers)
    print(json.dumps({
        "session_identifiers_available": identifiers is not None,
        "session_identifier_counts": {key: len(values) for key, values in (identifiers or {}).items()},
    }))
    for row in rows.values():
        print(json.dumps(row))
    if args.protected:
        if not identifiers or not any(identifiers.values()):
            raise SystemExit("Protected audit did not find any synthetic session identifiers")
        if any(not rows[service]["available"] for service in compose_sources):
            raise SystemExit("Protected audit could not read all Compose logs")
        if any(row["disclosures"] for row in rows.values()):
            raise SystemExit("Protected audit did not pass the disclosure check")
        missing = [f"{source}:{event}" for source, event in required
                   if source not in rows or event not in rows[source]["events"]]
        if missing:
            raise SystemExit("Missing protected audit events: " + ", ".join(missing))


if __name__ == "__main__":
    main()
