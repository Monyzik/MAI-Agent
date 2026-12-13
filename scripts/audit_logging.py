"""Isolated paired audit. Never print application messages or credentials."""

import argparse
import asyncio
import io
import json
import logging
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

MARK = "AUDIT_CLOSED_7129"
SID = "0e89e572-cc0d-480c-99ec-8145b5b61c5a"
TOKEN = "123456:FAKE_AUDIT_TELEGRAM_1234567"
CHAT = "872910235"
PROBES = {
    "query": "AUDIT_QUERY_4810",
    "field": MARK,
    "uuid": SID,
    "token": TOKEN,
    "chat": CHAT,
}
ROWS = []


def measure(case, source, status, text, evidence):
    leaks = [key for key, value in PROBES.items() if value in text]
    # Export only known constants. A matched marker is reported by category.
    codes = (
        "invalid_input",
        "hermes_unavailable",
        "document_unsupported",
        "image_too_large",
        "photo_download_failed",
        "multiple_statements",
        "database_error",
        "unexpected_stop_reason",
        "prompt_failed",
    )
    reason = next((code for code in codes if f"reason_code={code}" in text), None)
    ROWS.append(
        {
            "case": case,
            "source": source,
            "status": status,
            "event": evidence,
            "reason": reason,
            "leaks": leaks,
        }
    )


def listen():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


@contextmanager
def proxy(binary, root, tmp, port):
    with listen() as probe:
        public = probe.getsockname()[1]
    conf = (root / "frontend/nginx.conf").read_text(encoding="utf8")
    # Same locations and log formats. Only endpoints and file destinations change.
    listener_include = "include /etc/nginx/mai-agent/listener.conf;"
    if listener_include in conf:
        listener = (root / "frontend/nginx/local-listener.conf").read_text(encoding="utf8").strip()
        conf = conf.replace(listener_include, listener)
    conf = conf.replace("listen 80;", f"listen 127.0.0.1:{public};")
    conf = conf.replace("backend:8000", f"127.0.0.1:{port}")
    conf = conf.replace("/var/log/nginx/access.log", "logs/access.log")
    conf = conf.replace("/dev/null", "logs/suppressed.log")
    (tmp / "logs").mkdir()
    (tmp / "temp").mkdir()
    (tmp / "nginx.conf").write_text(
        """daemon off;
master_process off;
pid logs/nginx.pid;
error_log logs/error.log;
events {}
http {
    access_log logs/access.log combined;
    client_body_temp_path temp/body;
    proxy_temp_path temp/proxy;
    fastcgi_temp_path temp/fastcgi;
    uwsgi_temp_path temp/uwsgi;
    scgi_temp_path temp/scgi;
"""
        + conf
        + "\n}\n",
        encoding="utf8",
    )
    proc = subprocess.Popen(
        [binary, "-p", "./", "-e", "stderr", "-c", "nginx.conf"],
        cwd=tmp,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("nginx failed to start")
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", public)) == 0:
                    break
            time.sleep(0.02)
        else:
            raise TimeoutError("proxy startup")
        yield public
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)


def web(root, tmp, binary, capture):
    import uvicorn
    from app.db import SessionLocal
    from app.hermes_client import HermesUnavailableError, hermes_manager
    from app.main import app
    from app.models import AgentSession

    with SessionLocal() as db:
        db.add(AgentSession(id=UUID(SID), source="web", hermes_session_id=MARK))
        db.commit()
    access = io.StringIO()
    log = logging.getLogger("uvicorn.access")
    log.handlers = [logging.StreamHandler(access)]
    log.propagate = False
    log.setLevel(logging.INFO)
    with listen() as sock:
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.02)
            if not server.started:
                raise TimeoutError("backend startup")
            with proxy(binary, root, tmp, sock.getsockname()[1]) as port:
                path = tmp / "logs/access.log"
                for case, expected in [
                    ("web_ok", 200),
                    ("web_invalid", 422),
                    ("web_model", 503),
                ]:
                    start = path.stat().st_size if path.exists() else 0
                    a, b = access.tell(), capture.tell()
                    payload = {"broken": MARK} if expected == 422 else {"content": MARK}
                    error = HermesUnavailableError(MARK) if expected == 503 else None
                    with patch.object(
                        hermes_manager,
                        "prompt",
                        return_value=("OK", MARK),
                        side_effect=error,
                    ):
                        conn = HTTPConnection("127.0.0.1", port, timeout=10)
                        conn.request(
                            "POST",
                            f"/chat/sessions/{SID}/messages?q=AUDIT_QUERY_4810",
                            json.dumps(payload),
                            {"Content-Type": "application/json"},
                        )
                        reply = conn.getresponse()
                        body = reply.read().decode()
                        conn.close()
                    if reply.status != expected:
                        raise RuntimeError("unexpected HTTP status")
                    for _ in range(100):
                        if path.exists() and path.stat().st_size > start:
                            break
                        time.sleep(0.01)
                    nginx = path.read_bytes()[start:].decode()
                    uv = access.getvalue()[a:]
                    backend = capture.getvalue()[b:]
                    measure(case, "nginx", expected, nginx, str(expected) in nginx)
                    measure(case, "uvicorn", expected, uv, str(expected) in uv)
                    measure(
                        case,
                        "backend",
                        expected,
                        backend,
                        "event=web_request" in backend
                        and f"status_code={expected}" in backend,
                    )
                    measure(
                        case,
                        "web_reply",
                        expected,
                        body,
                        bool(
                            json.loads(body).get(
                                "content" if expected == 200 else "detail"
                            )
                        ),
                    )
        finally:
            server.should_exit = True
            thread.join(10)


async def telegram(capture):
    import httpx
    from app.hermes_client import HermesUnavailableError, hermes_manager
    from app.telegram_service import TelegramService
    from e2e_minimal_agent import make_png

    service = TelegramService()
    photo_bytes = make_png()
    photo = {"photo": [{"file_id": MARK, "file_size": len(photo_bytes)}], "caption": MARK}
    cases = [
        ("tg_text", {"text": MARK}, "success", "telegram_message_reply"),
        ("tg_photo", photo, "success", "telegram_message_reply"),
        (
            "tg_document",
            {"document": {"file_name": MARK}},
            "rejected",
            "document_unsupported",
        ),
        (
            "tg_large",
            {"caption": MARK, "photo": [{"file_id": MARK, "file_size": 10**9}]},
            "rejected",
            "image_too_large",
        ),
        ("tg_model", photo, "error", "hermes_unavailable"),
        ("tg_api", photo, "error", "photo_download_failed"),
    ]
    real_client = httpx.AsyncClient
    for case, message, status, code in cases:
        sent = []

        def transport(request, case=case, sent=sent):
            if request.url.path.endswith("/sendMessage"):
                sent.append(json.loads(request.content)["text"])
                return httpx.Response(200, json={"ok": True})
            if request.url.path.endswith("/getFile"):
                if case == "tg_api":
                    return httpx.Response(503, text=MARK)
                return httpx.Response(
                    200, json={"ok": True, "result": {"file_path": MARK + ".png"}}
                )
            return httpx.Response(200, content=photo_bytes)

        def client(**kwargs):
            return real_client(
                transport=httpx.MockTransport(transport), trust_env=False
            )

        error = HermesUnavailableError(MARK) if case == "tg_model" else None
        start = capture.tell()
        with (
            patch.object(service, "_ensure_session", return_value=(SID, MARK)),
            patch.object(
                hermes_manager, "prompt", return_value=("OK", MARK), side_effect=error
            ),
            patch("app.telegram_service.save_checkpoint"),
            patch("app.telegram_service.httpx.AsyncClient", client),
        ):
            update = {
                "update_id": 101,
                "message": {"chat": {"id": int(CHAT), "type": "private"}, **message},
            }
            await service._process_updates(TOKEN, "123456", [update], 101, 0)
        text = capture.getvalue()[start:]
        measure(
            case,
            "telegram",
            status,
            text,
            code in text
            and f"outcome={status}" in text
            and (case != "tg_api" or "status_code=503" in text),
        )
        measure(
            case,
            "tg_reply",
            status if sent else "no_reply",
            "".join(sent),
            len(sent) == 1
            and bool(sent[0])
            and (sent[0] == "OK") == (status == "success"),
        )


async def tools(capture):
    from app.db import FisSessionLocal
    from app.mcp_tools import mcp
    from app.synthetic_ege_registry import (
        SyntheticCandidateInput,
        SyntheticEgeInput,
        load_fixture,
    )
    from fastmcp import Client

    with FisSessionLocal() as db:
        load_fixture(
            db,
            [
                SyntheticCandidateInput(
                    candidate_id="SYN-9001", full_name=MARK, date_of_birth="2008-03-14"
                )
            ],
            [
                SyntheticEgeInput(
                    candidate_id="SYN-9001", subject="Test", year=2026, score=87
                )
            ],
        )
    async with Client(mcp) as client:
        start = capture.tell()
        result = await client.call_tool(
            "search_synthetic_ege_results",
            {"full_name": MARK, "date_of_birth": "2008-03-14"},
            raise_on_error=False,
        )
        if result.is_error or not isinstance(result.data, dict):
            raise RuntimeError("unexpected FIS search result")
        if "matches" in result.data:
            matches = result.data["matches"]
            scores = matches[0]["results"] if result.data.get("match_count") == len(matches) == 1 else []
        else:
            scores = result.data.get("results", [])
        if len(scores) != 1 or scores[0]["score"] != 87:
            raise RuntimeError("unexpected FIS search result")
        text = capture.getvalue()[start:]
        measure(
            "fis_search",
            "fastmcp",
            "success",
            text,
            "match_count=1" in text and "outcome=success" in text,
        )
        for case, sql, status in [
            ("sql_ok", f"SELECT 1 AS n /* {MARK} */", "success"),
            ("sql_invalid", f"SELECT 1; SELECT '{MARK}'", "rejected"),
            ("sql_db", f"SELECT * FROM missing_{MARK}", "error"),
        ]:
            start = capture.tell()
            result = await client.call_tool(
                "sql_query", {"sql": sql}, raise_on_error=False
            )
            if result.is_error != (status != "success"):
                raise RuntimeError("unexpected MCP status")
            text = capture.getvalue()[start:]
            measure(
                case,
                "fastmcp",
                status,
                text,
                "event=mcp_tool_call" in text and f"outcome={status}" in text,
            )
            measure(
                case, "mcp_reply", status, str(result.content), bool(result.content)
            )


async def acp(capture):
    from app.hermes_client import HermesClientManager, HermesUnavailableError

    for case, stop, status in [
        ("acp_ok", "end_turn", "success"),
        ("acp_refused", "refusal", "rejected"),
        ("acp_error", "error", "error"),
    ]:
        manager = HermesClientManager()
        callbacks = SimpleNamespace(messages=[])

        async def prompt(stop=stop, callbacks=callbacks, **kwargs):
            if stop == "error":
                raise RuntimeError(MARK)
            if stop == "end_turn":
                callbacks.messages.append("OK")
            return SimpleNamespace(stop_reason=stop)

        entry = SimpleNamespace(
            connection=SimpleNamespace(prompt=prompt),
            callbacks=callbacks,
            history=[],
            session_id=MARK,
            mcp_token=MARK,
        )
        start = capture.tell()
        with patch.object(manager, "_open", AsyncMock(return_value=entry)):
            try:
                answer, _ = await manager.prompt(SID, MARK, MARK)
            except HermesUnavailableError:
                if status != "error":
                    raise
            else:
                if status == "error" or bool(answer) != (status == "success"):
                    raise RuntimeError("unexpected ACP outcome")
        text = capture.getvalue()[start:]
        measure(
            case,
            "acp",
            status,
            text,
            "channel=acp" in text and f"outcome={status}" in text,
        )


def hermes_files(root, tmp):
    import hermes_logging

    if (root / "backend/app/safe_acp.py").exists():
        from app.safe_acp import install_safe_logging

        install_safe_logging()
    folder = hermes_logging.setup_logging(hermes_home=tmp / "profile")
    hermes_logging.set_session_context(SID)
    logger = logging.getLogger("agent.conversation_loop")
    for level in ("INFO", "WARNING", "ERROR"):
        paths = [folder / "agent.log"]
        if level != "INFO":
            paths.append(folder / "errors.log")
        before = [p.stat().st_size if p.exists() else 0 for p in paths]
        try:
            raise RuntimeError(MARK)
        except RuntimeError:
            logger.log(
                getattr(logging, level), "msg=%s", MARK, exc_info=level == "ERROR"
            )
        hermes_logging.flush_log_queue()
        for path, pos in zip(paths, before, strict=True):
            text = path.read_bytes()[pos:].decode()
            measure("file_" + level.lower(), path.name, level, text, level in text)
    hermes_logging.clear_session_context()
    logging.shutdown()


def run(root, tmp, binary, capture):
    sys.path.insert(0, str(root / "backend"))
    os.chdir(tmp)
    os.environ.update(
        APP_ENV="test",
        DATABASE_URL="sqlite:///audit.db",
        HERMES_HOME=str(tmp / "profile"),
        FASTMCP_HOME=str(tmp / "mcp"),
        TELEGRAM_BOT_TOKEN="",
        LLM_API_KEY="",
    )
    logging.basicConfig(level=logging.INFO, stream=capture, force=True)
    from app.db import Base, engine, fis_engine, own_engine
    from app.main import app  # noqa: F401

    Base.metadata.create_all(engine)
    try:
        web(root, tmp, binary, capture)
        asyncio.run(telegram(capture))
        asyncio.run(tools(capture))
        asyncio.run(acp(capture))
        hermes_files(root, tmp)
    finally:
        for db in (engine, own_engine, fis_engine):
            db.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("--nginx", required=True, type=Path)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    cwd = Path.cwd()
    capture = io.StringIO()
    with (
        TemporaryDirectory() as tmp,
        redirect_stdout(capture),
        redirect_stderr(capture),
    ):
        try:
            run(args.root.resolve(), Path(tmp), str(args.nginx.resolve()), capture)
        finally:
            os.chdir(cwd)
    if len(ROWS) != 39 or len({(r["case"], r["source"]) for r in ROWS}) != 39:
        raise RuntimeError("incomplete audit")
    print(json.dumps(ROWS, ensure_ascii=True))
    missing_code = any(
        row["source"] in {"backend", "acp", "fastmcp", "telegram"}
        and row["status"] not in {200, "success"}
        and not row["reason"]
        for row in ROWS
    )
    if not args.baseline and (
        missing_code or any(row["leaks"] or not row["event"] for row in ROWS)
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
