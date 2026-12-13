import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def audit_scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import collect_live_logging
    import live_mcp_logging
    import live_web_logging

    return collect_live_logging, live_mcp_logging, live_web_logging


def test_collector_checks_actual_session_identifiers(audit_scripts, monkeypatch, capsys):
    collector, _, _ = audit_scripts
    session = "52fc2c3a-6554-4a2d-a4ba-4089d1c1fa40"
    acp_session = "synthetic-session-for-logging-test"

    def fake_run(command, *args):
        if args[0] == "config":
            raw = {"services": {name: {"environment": {}} for name in ("backend", "postgres")}}
        elif "python" in args:
            raw = [[session, "web", acp_session, None]]
        else:
            raw = {}
        return SimpleNamespace(returncode=0, stdout=json.dumps(raw), stderr="")

    markers = {"web_session": {session}, "hermes_session": {acp_session}}
    monkeypatch.setattr(collector, "run", fake_run)
    assert {key: values for key, values in collector.session_markers([]).items() if values} == markers
    result = collector.summarize("backend", f"{session} {acp_session}", True, markers)
    assert result["disclosures"] == ["web_session", "hermes_session"]
    monkeypatch.setattr(sys, "argv", ["audit", "--protected", "--since", "2026-12-13T00:00:00Z", "--", "compose"])
    collector.main()
    output = capsys.readouterr().out
    assert session not in output and acp_session not in output
    assert json.loads(output.splitlines()[0])["session_identifier_counts"]["web_session"] == 1


@pytest.mark.parametrize("problem,expected", [
    ("missing_ids", "synthetic session identifiers"),
    ("unavailable_gateway", "could not read all Compose logs"),
])
def test_protected_collector_requires_identifiers_and_logs(audit_scripts, monkeypatch, problem, expected):
    collector, _, _ = audit_scripts
    services = {service: {"environment": {}} for service in collector.COMPOSE_LOG_SOURCES}
    markers = {"web_session": set() if problem == "missing_ids" else {"synthetic-session"}}
    monkeypatch.setattr(collector, "compose_services", lambda command: services)
    monkeypatch.setattr(collector, "session_markers", lambda command: markers)
    monkeypatch.setattr(collector, "run", lambda *args: SimpleNamespace(
        returncode=1 if args[-1] == "hermes-egress" and problem == "unavailable_gateway" else 0,
        stdout="", stderr="",
    ))
    monkeypatch.setattr(sys, "argv", ["audit", "--protected", "--since", "2026-12-13T00:00:00Z", "--", "compose"])
    with pytest.raises(SystemExit, match=expected):
        collector.main()


@pytest.mark.parametrize("mode,reply,available,success", [
    ("--protected", "OK", True, True),
    ("--protected", "OK", False, False),
    ("--protected", "unexpected", True, False),
    (None, "unexpected", True, True),
])
def test_web_audit_enforces_protected_result(audit_scripts, monkeypatch, mode, reply, available, success):
    _, _, web = audit_scripts
    replies = iter([(201, {"id": "836a07eb-5afb-490c-8e04-057167507da0"}),
                    (200, {"content": reply}), (422, {}), (422, {})])

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            status, body = next(replies)
            return SimpleNamespace(status=status, read=lambda: json.dumps(body).encode())

        def close(self):
            pass

    monkeypatch.setattr(web.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(web, "compose_services", lambda command: {})
    monkeypatch.setattr(web, "config_secrets", lambda services: {})
    monkeypatch.setattr(web, "session_markers", lambda command: {
        "web_session": {"836a07eb-5afb-490c-8e04-057167507da0"},
    })
    monkeypatch.setattr(web, "run", lambda *args: SimpleNamespace(
        returncode=1 if args[-1] == "postgres" and not available else 0,
        stdout="event=web_request\nevent=acp_prompt\nevent=proxy_request", stderr=""
    ))
    monkeypatch.setattr(sys, "argv", ["audit", *([mode] if mode else []), "--url",
                                     "http://127.0.0.1:12345", "--", "compose"])
    if success:
        web.main()
    else:
        with pytest.raises(SystemExit, match="web_success"):
            web.main()


@pytest.mark.parametrize("mode,disclosure,success", [
    ("--protected", False, True),
    ("--protected", True, False),
    (None, True, True),
])
def test_mcp_audit_enforces_protected_result(audit_scripts, monkeypatch, mode, disclosure, success):
    _, mcp, _ = audit_scripts

    async def probe(capture, rows):
        for case, codes in [
            ("sql_success", []),
            ("sql_refused", ["multiple_statements"]),
            ("sql_database_error", ["database_error"]),
        ]:
            rows.append({"case": case, "expected_result": True, "client_response": True,
                         "client_disclosure": disclosure, "log_event": True,
                         "log_disclosure": False, "reason_codes": codes})

    monkeypatch.setattr(mcp, "probe", probe)
    monkeypatch.setattr(sys, "argv", ["audit", *([mode] if mode else [])])
    if success:
        mcp.main()
    else:
        with pytest.raises(SystemExit, match="Protected FastMCP audit did not pass"):
            mcp.main()
