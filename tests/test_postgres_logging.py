"""Opt-in regression against an isolated Docker Compose PostgreSQL service."""

import datetime
import os
import shlex
import subprocess
import uuid

import pytest


def test_postgres_logs_keep_lifecycle_events_without_query_payloads():
    compose = os.environ.get("MAI_LOG_AUDIT_COMPOSE")
    if not compose:
        pytest.skip("Set MAI_LOG_AUDIT_COMPOSE to the isolated project command")
    command = shlex.split(compose)

    def run(*args, statement=None):
        return subprocess.run(
            [*command, *args], input=statement, capture_output=True, text=True, timeout=30
        )

    marker = "mai_audit_" + uuid.uuid4().hex
    start = datetime.datetime.now(datetime.timezone.utc).isoformat()
    query = run(
        "exec", "-T", "postgres", "sh", "-c",
        'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
        statement=f"SELECT * FROM {marker};",
    )
    assert query.returncode == 3, "The synthetic query must reach PostgreSQL and fail"
    assert marker in query.stderr, "PostgreSQL must report the expected missing relation"

    recent = run("logs", "--no-log-prefix", "--since", start, "postgres")
    assert recent.returncode == 0
    assert marker not in recent.stdout + recent.stderr, "PostgreSQL logged query data"

    lifecycle = run("logs", "--no-log-prefix", "postgres")
    assert lifecycle.returncode == 0
    assert "database system is ready to accept connections" in lifecycle.stdout + lifecycle.stderr
