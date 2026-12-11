import logging
import re
from typing import Any

# Explicit allowlist of diagnostic fields permitted in application logs.
ALLOWED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "event",
        "channel",
        "outcome",
        "reason_code",
        "update_id",
        "tool_name",
        "duration_ms",
        "status_code",
        "has_text",
        "has_image",
        "text_length",
        "row_count",
        "affected_rows",
        "limit",
        "offset",
        "match_count",
        "ambiguous",
        "attempt",
    }
)


def sanitize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Only internal codes and numeric metrics may cross the log boundary."""
    sanitized = {}
    for key, value in fields.items():
        if key not in ALLOWED_LOG_FIELDS:
            continue
        if key in {"event", "channel", "outcome", "reason_code", "tool_name"}:
            if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,64}", value):
                sanitized[key] = value
        elif type(value) in (int, float, bool):
            sanitized[key] = value
    return sanitized


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    *,
    channel: str,
    outcome: str,
    reason_code: str | None = None,
    **fields: Any,
) -> None:
    payload = sanitize_fields(
        {
            "event": event,
            "channel": channel,
            "outcome": outcome,
            "reason_code": reason_code,
            **fields,
        }
    )
    formatted = " ".join(f"{k}={v}" for k, v in payload.items())
    logger.log(level, formatted)


class SafeAccessFilter(logging.Filter):
    """Keep Uvicorn's five-argument AccessFormatter contract without the URI."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return False
        _, method, path, version, status = record.args
        route = "/chat/*" if str(path).startswith("/chat/") else "/other"
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
            method = "OTHER"
        record.args = ("-", method, route, version, status)
        return True
