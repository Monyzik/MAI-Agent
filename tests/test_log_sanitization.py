import asyncio
import logging
from datetime import date
from io import BytesIO
from unittest.mock import AsyncMock, call, patch

import pytest
from app import mcp_tools
from app.hermes_client import HermesClientManager, HermesUnavailableError
from app.safe_logging import sanitize_fields
from app.telegram_service import TelegramService
from fastmcp.exceptions import ToolError
from PIL import Image


def test_allowlist_drops_sensitive_and_unknown_fields() -> None:
    cleaned = sanitize_fields(
        {
            "event": "test_event",
            "channel": "telegram",
            "outcome": "success",
            "text": "Иванов Иван Иванович паспорт 4510 123456",
            "full_name": "Петров Пётр",
            "date_of_birth": "2007-05-12",
            "candidate_id": "SYN-1001",
            "sql": "SELECT * FROM applicants",
            "data": "base64imagedata",
            "chat_id": "1497275653",
            "session_id": "bot123456:AAFakeSecretTokenValue",
        }
    )
    assert cleaned["event"] == "test_event"
    assert "session_id" not in cleaned
    for forbidden in (
        "text",
        "full_name",
        "date_of_birth",
        "candidate_id",
        "sql",
        "data",
        "chat_id",
    ):
        assert forbidden not in cleaned


def test_telegram_logs_success_rejection_and_error_without_dialog_or_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    service = TelegramService()
    secret_token = "999888777:AASecretTokenLeakCheck123"
    secret_dialog = "Секретный текст анкеты абитуриента Смирнов Алексей 2008-01-15"

    # 1. Success path
    with (
        patch.object(
            service, "_ensure_session", AsyncMock(return_value=("sess-1", "hermes-1"))
        ),
        patch(
            "app.telegram_service.hermes_manager.prompt",
            AsyncMock(return_value=("Ответ агента", "hermes-1")),
        ),
        patch.object(service, "_send", AsyncMock()),
    ):
        asyncio.run(
            service._handle_update(
                secret_token,
                {
                    "update_id": 101,
                    "message": {"chat": {"id": 777001, "type": "private"}, "text": secret_dialog},
                },
            )
        )

    # 2. Rejected path (unsupported document)
    with patch.object(service, "_send", AsyncMock()):
        asyncio.run(
            service._handle_update(
                secret_token,
                {
                    "update_id": 102,
                    "message": {
                        "chat": {"id": 777001, "type": "private"},
                        "document": {"file_name": "anketa_secret.pdf"},
                    },
                },
            )
        )

    # 3. Error path (Hermes unavailable)
    with (
        patch.object(
            service, "_ensure_session", AsyncMock(return_value=("sess-1", "hermes-1"))
        ),
        patch(
            "app.telegram_service.hermes_manager.prompt",
            AsyncMock(side_effect=HermesUnavailableError("ACP down")),
        ),
        patch.object(service, "_send", AsyncMock()),
    ):
        asyncio.run(
            service._handle_update(
                secret_token,
                {
                    "update_id": 103,
                    "message": {"chat": {"id": 777001, "type": "private"}, "text": secret_dialog},
                },
            )
        )

    logs = caplog.text
    assert "outcome=success" in logs
    assert "outcome=rejected" in logs
    assert "reason_code=document_unsupported" in logs
    assert "outcome=error" in logs
    assert "reason_code=hermes_unavailable" in logs

    assert secret_dialog not in logs
    assert "Смирнов" not in logs
    assert "anketa_secret.pdf" not in logs
    assert secret_token not in logs
    assert "777001" not in logs


def test_mcp_tools_logs_success_rejection_and_error_without_applicant_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    secret_name = "Козлов Дмитрий Сергеевич"
    secret_dob = date(2007, 9, 10)
    secret_sql = "SELECT * FROM applicants WHERE full_name = 'Козлов Дмитрий Сергеевич'"

    class DummyContext:
        def __enter__(self):
            return object()

        def __exit__(self, exc_type, exc, tb):
            return False

    search_fn = getattr(
        mcp_tools.search_synthetic_ege_results,
        "fn",
        mcp_tools.search_synthetic_ege_results,
    )
    sql_fn = getattr(mcp_tools.sql_query, "fn", mcp_tools.sql_query)

    # 1. Success path
    with (
        patch.object(mcp_tools, "FisSessionLocal", return_value=DummyContext()),
        patch.object(
            mcp_tools,
            "_lookup_scores",
            return_value=(
                {"results": [{"subject": "Математика", "year": 2026, "score": 94}]},
                None,
            ),
        ),
    ):
        search_fn(secret_name, secret_dob)

    # 2. Rejected path (multi-statement SQL)
    with pytest.raises(ValueError):
        sql_fn(f"{secret_sql}; SELECT 1")

    # 3. Error path (DB execution failure)
    with (
        patch.object(mcp_tools, "OwnSessionLocal", return_value=DummyContext()),
        patch.object(mcp_tools, "run_sql", side_effect=RuntimeError("db failure")),
        pytest.raises(ToolError),
    ):
        sql_fn(secret_sql)

    logs = caplog.text
    assert "tool_name=search_synthetic_ege_results" in logs
    assert "outcome=success" in logs
    assert "match_count=1" in logs
    assert "outcome=rejected" in logs
    assert "reason_code=multiple_statements" in logs
    assert "outcome=error" in logs

    assert secret_name not in logs
    assert "2007-09-10" not in logs
    assert "SYN-9001" not in logs
    assert "SELECT 1" not in logs
    assert "applicants" not in logs


def test_acp_client_logs_rejection_without_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    manager = HermesClientManager()
    with (
        patch("app.hermes_client.get_settings") as mock_settings,
        pytest.raises(HermesUnavailableError),
    ):
        mock_settings.return_value.acp_socket = None
        mock_settings.return_value.acp_transport = "http"
        mock_settings.return_value.hermes_max_processes = 4
        asyncio.run(manager.start_session("sess-acp-1"))

    assert "channel=acp" in caplog.text
    assert "outcome=rejected" in caplog.text
    assert "reason_code=unsupported_transport" in caplog.text


@pytest.mark.parametrize(
    "case,status,code",
    [
        ("success", 200, None),
        ("invalid", 422, "invalid_input"),
        ("model", 503, "hermes_unavailable"),
        ("db", 503, "database_error"),
    ],
)
def test_web_diagnostics(client, caplog, case, status, code):
    from app.hermes_client import hermes_manager
    from sqlalchemy.exc import OperationalError

    caplog.set_level(logging.INFO)
    marker = "AUDIT_PRIVATE_WEB"
    with patch.object(
        hermes_manager, "start_session", return_value="private_hermes_id"
    ):
        sid = client.post("/chat/sessions", json={}).json()["id"]
    caplog.clear()
    payload = {"broken": marker} if case == "invalid" else {"content": marker}
    error = {
        "model": HermesUnavailableError(marker),
        "db": OperationalError(marker, {}, Exception(marker)),
    }.get(case)
    with patch.object(
        hermes_manager,
        "prompt",
        side_effect=error,
        return_value=("OK", "private_hermes_id"),
    ):
        response = client.post(f"/chat/sessions/{sid}/messages", json=payload)
    assert response.status_code == status
    assert f"status_code={status}" in caplog.text
    if code:
        assert f"reason_code={code}" in caplog.text
    for secret in (marker, sid, "private_hermes_id"):
        assert secret not in caplog.text + response.text


def test_uvicorn_access_formatter_drops_credentials():
    from app.safe_logging import SafeAccessFilter
    from uvicorn.logging import AccessFormatter

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "POST", "/chat/sessions/PRIVATE?token=SECRET", "1.1", 422),
        None,
    )
    assert SafeAccessFilter().filter(record)
    text = AccessFormatter("%(request_line)s %(status_code)s", use_colors=False).format(
        record
    )
    assert "422" in text and "/chat/*" in text
    assert "PRIVATE" not in text and "SECRET" not in text


@pytest.mark.parametrize("case", ["ok", "too_large", "api", "model"])
def test_photo_caption_and_errors(case, caplog):
    import httpx

    marker = "AUDIT_PRIVATE_PHOTO"
    caplog.set_level(logging.INFO)
    service = TelegramService()
    buffer = BytesIO()
    Image.new("RGB", (4, 4), (0, 40, 100)).save(buffer, format="JPEG")
    photo = {"file_id": marker, "file_size": 10**10 if case == "too_large" else len(buffer.getvalue())}
    message = {"chat": {"id": 123456789, "type": "private"}, "caption": marker, "photo": [photo]}
    with (
        patch.object(service, "_send") as send,
        patch.object(
            service, "_ensure_session", return_value=("private_session", "private_acp")
        ),
        patch.object(
            service,
            "_download_file",
            return_value=("x.jpg", buffer.getvalue()),
            side_effect=httpx.ConnectError(marker) if case == "api" else None,
        ),
        patch(
            "app.telegram_service.hermes_manager.prompt",
            return_value=("OK", "private_acp"),
            side_effect=HermesUnavailableError(marker) if case == "model" else None,
        ) as prompt,
    ):
        asyncio.run(
            service._handle_update("token", {"update_id": 1, "message": message})
        )
    send.assert_awaited_once()
    assert prompt.await_count == int(case in {"ok", "model"})
    assert ("OK" == send.await_args.args[-1]) == (case == "ok")
    expected = {
        "ok": "event=telegram_message_reply",
        "too_large": "image_too_large",
        "api": "photo_download_failed",
        "model": "hermes_unavailable",
    }[case]
    assert expected in caplog.text
    for secret in (marker, "123456789", "private_session", "private_acp"):
        assert secret not in caplog.text + send.await_args.args[-1]


@pytest.mark.parametrize(
    "tool,arguments,code",
    [
        ("sql_query", {"sql": "SELECT * FROM AUDIT_PRIVATE_TABLE"}, "database_error"),
        (
            "sql_query",
            {"sql": "SELECT 1", "limit": "AUDIT_PRIVATE_LIMIT"},
            "invalid_arguments",
        ),
        (
            "get_synthetic_ege_results",
            {"candidate_id": "AUDIT_PRIVATE_ID"},
            "candidate_not_found",
        ),
    ],
)
def test_fastmcp_wire_error(tool, arguments, code, caplog, capsys):
    from fastmcp import Client

    async def scenario():
        async with Client(mcp_tools.mcp) as client:
            return await client.call_tool(tool, arguments, raise_on_error=False)

    caplog.set_level(logging.INFO)
    result = asyncio.run(scenario())
    captured = capsys.readouterr()
    assert result.is_error
    assert f"reason_code={code}" in caplog.text
    assert (
        "AUDIT_PRIVATE"
        not in str(result.content) + captured.out + captured.err + caplog.text
    )


def test_hermes_record_factory_drops_context_and_traceback(monkeypatch):
    import sys
    from types import SimpleNamespace

    from app.safe_acp import install_safe_logging

    # The base backend test extra does not require a Hermes installation.
    monkeypatch.setitem(sys.modules, "hermes_logging", SimpleNamespace())
    original = logging.getLogRecordFactory()
    try:
        install_safe_logging()
        try:
            raise RuntimeError("PRIVATE_FAILURE")
        except RuntimeError:
            record = logging.getLogger("agent.PRIVATE_ID").makeRecord(
                "agent.PRIVATE_ID",
                logging.ERROR,
                "",
                1,
                "msg=%s",
                ("PRIVATE_BODY",),
                sys.exc_info(),
            )
        formatted = logging.Formatter("%(name)s%(session_tag)s %(message)s").format(
            record
        )
        assert "PRIVATE" not in formatted
        assert "channel=acp severity=ERROR" in formatted
    finally:
        logging.setLogRecordFactory(original)


def test_failed_telegram_delivery_retains_retry_status(caplog):
    import httpx

    caplog.set_level(logging.INFO)
    service = TelegramService()
    request = httpx.Request(
        "POST", "https://example.invalid/botPRIVATE_TOKEN/sendMessage"
    )
    error = httpx.HTTPStatusError(
        "PRIVATE_BODY", request=request, response=httpx.Response(503, request=request)
    )
    update = {"update_id": 42, "message": {"chat": {"id": 101, "type": "private"}, "text": "/help"}}
    with (
        patch.object(service, "_post", side_effect=error),
        patch("app.telegram_service.save_checkpoint") as save,
    ):
        assert asyncio.run(
            service._process_updates("PRIVATE_TOKEN", "id", [update], 42, 0)
        ) == (42, 1)
    save.assert_called_once_with("id", 42, 1)
    assert "reason_code=telegram_api_failed" in caplog.text
    assert "status_code=503" in caplog.text
    assert "PRIVATE" not in caplog.text


@pytest.mark.parametrize("full_path", [False, True])
def test_hermes_launcher_uses_safe_entrypoint_for_installed_executable(monkeypatch, tmp_path, full_path):
    import sys
    import sysconfig
    from types import SimpleNamespace

    from app import hermes_client

    installed = tmp_path / "hermes-acp"
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path))
    monkeypatch.setattr(
        hermes_client,
        "get_settings",
        lambda: SimpleNamespace(
            acp_transport="stdio",
            acp_socket=None,
            hermes_command=str(installed) if full_path else "hermes-acp",
            hermes_cwd=str(tmp_path),
        ),
    )
    spawn = AsyncMock(side_effect=OSError("PRIVATE_FAILURE"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(HermesUnavailableError):
        asyncio.run(HermesClientManager()._start("session", None))
    command = spawn.await_args.args
    assert command[0] == sys.executable
    assert command[1].endswith("/safe_acp.py")


@pytest.mark.parametrize("failed", [False, True])
def test_acp_prompt_uses_rpc_status_not_response_text(caplog, failed):
    from types import SimpleNamespace

    from acp import RequestError

    manager = HermesClientManager()
    messages = []
    answer = "Error: так начинается пример для документации"

    async def prompt(**kwargs):
        if failed:
            raise RequestError.internal_error({"detail": "PRIVATE_PAYLOAD"})
        messages.append(answer)
        return SimpleNamespace(stop_reason="end_turn")

    entry = SimpleNamespace(
        callbacks=SimpleNamespace(messages=messages),
        session_id="PRIVATE_ACP",
        connection=SimpleNamespace(prompt=prompt),
        history=[],
        mcp_token="synthetic-turn-token",
        proposal=None,
    )
    with patch.object(manager, "_open", return_value=entry):
        if failed:
            with pytest.raises(HermesUnavailableError) as caught:
                asyncio.run(manager.prompt("PRIVATE_WEB", "PRIVATE_ACP", "PRIVATE_PROMPT"))
            assert not entry.history
            assert "reason_code=prompt_failed" in caplog.text
            assert "PRIVATE" not in caplog.text + str(caught.value)
        else:
            assert asyncio.run(manager.prompt("PRIVATE_WEB", "PRIVATE_ACP", "PRIVATE_PROMPT")) == (
                answer,
                "PRIVATE_ACP",
            )
            assert entry.history[-1] == {"role": "assistant", "content": answer}


@pytest.mark.parametrize("failure", ["result", "exception", None])
def test_safe_acp_distinguishes_structured_turn_failure(monkeypatch, failure):
    from types import SimpleNamespace

    from acp import RequestError
    from acp_adapter.server import HermesACPAgent
    from agent import turn_finalizer
    from app.safe_acp import install_safe_prompt_errors
    from run_agent import AIAgent

    def run(agent):
        if failure == "exception":
            raise RuntimeError("PRIVATE_PAYLOAD")
        if failure == "result":
            return {"final_response": "PRIVATE_PAYLOAD", "failed": True}
        return {"final_response": "Error: useful answer", "failed": False}

    async def prompt(agent):
        # Hermes copies the active context to the conversation worker.
        result = await asyncio.to_thread(AIAgent.run_conversation, None)
        agent.updates.append(result.get("final_response"))

    monkeypatch.setattr(turn_finalizer, "finalize_turn", turn_finalizer.finalize_turn)
    monkeypatch.setattr(AIAgent, "run_conversation", run)
    monkeypatch.setattr(HermesACPAgent, "prompt", prompt)
    install_safe_prompt_errors()
    agent = SimpleNamespace(updates=[])
    if failure:
        with pytest.raises(RequestError) as caught:
            asyncio.run(HermesACPAgent.prompt(agent))
        assert agent.updates == [""]
        assert "PRIVATE" not in str(caught.value)
    else:
        asyncio.run(HermesACPAgent.prompt(agent))
        assert agent.updates == ["Error: useful answer"]


def test_telegram_get_file_error_replies_safely_and_advances_queue(caplog):
    import json

    import httpx

    caplog.set_level(logging.INFO)
    service = TelegramService()
    token = "PRIVATE_TOKEN"
    marker = "PRIVATE_PAYLOAD"
    sent = []
    calls = []

    async def post(request):
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append(method)
        if method == "getFile":
            return httpx.Response(400, json={"ok": False, "description": marker})
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient
    updates = [
        {
            "update_id": 41,
            "message": {"chat": {"id": 101, "type": "private"}, "photo": [{"file_id": marker}], "caption": marker},
        },
        {"update_id": 42, "message": {"chat": {"id": 101, "type": "private"}, "document": {"file_name": marker}}},
    ]
    with (
        patch(
            "app.telegram_service.httpx.AsyncClient",
            side_effect=lambda **kwargs: client(transport=httpx.MockTransport(post), **kwargs),
        ),
        patch("app.telegram_service.save_checkpoint") as save,
    ):
        assert asyncio.run(service._process_updates(token, "audit", updates, 41, 0)) == (43, 0)
    assert calls == ["getFile", "sendMessage", "sendMessage"]
    assert save.call_args_list == [call("audit", 42, 0), call("audit", 43, 0)]
    assert sent == [
        "Не удалось получить изображение.",
        "Пока поддерживаются только текст и изображения.",
    ]
    for expected in (
        "event=telegram_photo_download",
        "reason_code=photo_download_failed",
        "status_code=400",
        "reason_code=document_unsupported",
    ):
        assert expected in caplog.text
    assert token not in caplog.text
    assert marker not in caplog.text
