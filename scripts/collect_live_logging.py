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
}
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


def config_secrets(command):
    result = run(command, "config", "--format", "json")
    if result.returncode:
        raise SystemExit("Unable to read effective audit configuration")
    services = json.loads(result.stdout)["services"]
    settings = services["backend"]["environment"]
    secrets = {
        label: value for label, keys in {
            "telegram_token": ("TELEGRAM_BOT_TOKEN",),
            "model_key": ("LLM_API_KEY", "OPENAI_API_KEY"),
        }.items() if (value := next((settings[k] for k in keys if settings.get(k)), None))
    }
    if password := services["postgres"]["environment"].get("POSTGRES_PASSWORD"):
        secrets["database_password"] = password
    return secrets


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
        "disclosures": [category for category, value in markers.items() if value in raw],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", required=True, help="UTC time such as 2026-01-01T10:00:00Z")
    parser.add_argument("compose", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.compose[1:] if args.compose[:1] == ["--"] else args.compose
    if not command:
        parser.error("Provide the isolated Compose command after --")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", args.since):
        parser.error("--since must be a UTC timestamp with second precision")
    markers = {**MARKERS, **config_secrets(command)}
    for service in ("backend", "frontend", "postgres"):
        result = run(command, "logs", "--no-log-prefix", "--since", args.since, service)
        raw = log_out(result) if result.returncode == 0 else ""
        print(json.dumps(summarize(service, raw, result.returncode == 0, markers)))
    since = args.since.replace("T", " ").removesuffix("Z")
    for filename in ("agent.log", "errors.log"):
        result = run(command, "exec", "-T", "backend", "sh", "-c",
                     'cat "/root/.hermes/logs/$1" 2>/dev/null', "sh", filename)
        raw = "\n".join(since_file(result.stdout, since))
        print(json.dumps(summarize(filename, raw, result.returncode == 0, markers)))


if __name__ == "__main__":
    main()
