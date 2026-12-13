"""Run the project's Hermes profile against synthetic loopback receivers and SQLite."""

import asyncio
import base64
import json
import os
import shutil
import socket
import sqlite3
import sys
from contextlib import chdir, closing
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI, Request
from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_ID = "SYN-E2E-PRIVATE-ID"
PERSON = "Synthetic Test Person"
BIRTH = "2000-01-01"
IMAGE_MARKER = "SYNTHETIC_IMAGE_PRIVATE_TAG"
PHONE = "+7 (000) 123-45-67"
PUBLIC_LINK = "https://priem.mai.ru/base/apply/"
LINK_MARKER = "SYNTHETIC_LINK_PRIVATE_TAG"


def unwrap_tool(content):
    if content.startswith("<untrusted_tool_result "):
        content = content.split("\n\n", 1)[1].rsplit("\n</untrusted_tool_result>", 1)[0]
    payload = json.loads(content)
    if "structuredContent" in payload:
        assert json.loads(payload["result"]) == payload["structuredContent"]
        return payload["structuredContent"]
    return payload.get("result", payload)


def title_requests(observations):
    return [
        body for body in observations if not body.get("tools") and any(
            isinstance(msg.get("content"), str)
            and msg["content"].startswith("User: ")
            and "\n\nAssistant: " in msg["content"]
            for msg in body["messages"] if msg["role"] == "user"
        )
    ]


def model_receiver(observations):
    receiver = FastAPI()

    @receiver.post("/v1/chat/completions")
    async def complete(request: Request):
        payload = await request.json()
        observations.append(payload)
        last = payload["messages"][-1]
        content = last.get("content") or ""
        message = {"role": "assistant", "content": "Synthetic reply"}
        suffix = None
        if last["role"] == "user" and isinstance(content, str) and payload.get("tools"):
            if "CASE_EGE" in content:
                suffix = "search_synthetic_ege_results"
                args = {"full_name": PERSON, "date_of_birth": BIRTH}
            elif "CASE_SUMMARY" in content:
                suffix = "sql_query"
                args = {"sql": "SELECT COUNT(*) AS n, AVG(score) AS mean FROM ege_scores"}
            elif "CASE_DOCUMENTS" in content:
                message["content"] = f"Подать документы: {PUBLIC_LINK}?ref={LINK_MARKER}"
        if suffix:
            tool = next(
                t["function"]["name"]
                for t in payload["tools"]
                if t["function"]["name"].endswith(suffix)
            )
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{suffix}",
                        "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args)},
                    }
                ],
            }
        elif last["role"] == "tool":
            result = unwrap_tool(last["content"])
            if "rows" in result:
                assert result["columns"] == ["n", "mean"]
                row = result["rows"][0]
                assert set(row) == {"n", "mean"}
                message["content"] = f"Count={row['n']}; Mean={row['mean']}"
        finish = "tool_calls" if suffix else "stop"
        common = {"id": "synthetic", "created": 0, "model": payload["model"]}
        if payload.get("stream"):
            from fastapi.responses import StreamingResponse

            async def events():
                if suffix:
                    message["tool_calls"][0]["index"] = 0
                for delta, reason in ((message, None), ({}, finish)):
                    data = {
                        **common,
                        "object": "chat.completion.chunk",
                        "choices": [
                            {"index": 0, "delta": delta, "finish_reason": reason}
                        ],
                    }
                    yield f"data: {json.dumps(data)}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(events(), media_type="text/event-stream")
        return {
            **common,
            "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        }

    return receiver


async def exercise(base, profile, observations):
    from app.db import SessionLocal
    from app.hermes_client import hermes_manager
    from app.telegram_service import telegram_service

    async with httpx.AsyncClient(base_url=base, timeout=45, trust_env=False) as client:

        async def create():
            response = await client.post("/chat/sessions", json={})
            response.raise_for_status()
            return response.json()["id"]

        async def send(sid, content, **extra):
            response = await client.post(
                f"/chat/sessions/{sid}/messages", json={"content": content, **extra}
            )
            if not response.is_success:
                raise RuntimeError(
                    f"Backend prompt status={response.status_code}: {response.text}"
                )
            return response.json()["content"]

        sid = await create()
        answer = await send(sid, f"CASE_EGE {PERSON}, {BIRTH}")
        assert "/confirm_ege " in answer
        search_payloads = observations[:]
        assert any(
            PERSON in str(msg["content"]) and BIRTH in str(msg["content"])
            for body in search_payloads
            for msg in body["messages"]
            if msg["role"] == "user"
        )
        tool_messages = [
            msg
            for body in search_payloads
            for msg in body["messages"]
            if msg["role"] == "tool"
        ]
        assert tool_messages
        for msg in tool_messages:
            assert unwrap_tool(msg["content"]) == {
                "results": [{"subject": "Mathematics", "year": 2025, "score": 90}]
            }
        history = await client.get(f"/chat/sessions/{sid}/messages")
        history.raise_for_status()
        assert [row["role"] for row in history.json()] == ["user", "assistant"]
        assert "/confirm_ege" not in str(history.json())
        print(
            "Web search: request fields",
            sorted(search_payloads[-1]),
            "MCP output only scores",
            flush=True,
        )

        if "--baseline-titles" in sys.argv[1:]:
            async with asyncio.timeout(8):
                while not title_requests(observations):
                    await asyncio.sleep(0.05)
            titles = title_requests(observations)
            assert any(PERSON in str(body["messages"]) and BIRTH in str(body["messages"]) for body in titles)
            print("Baseline auxiliary title request:", sorted(titles[0]),
                  "roles=system,user; user message contains first exchange and lookup inputs", flush=True)
            return

        start = len(observations)
        summary = await send(await create(), "CASE_SUMMARY")
        assert summary == "Count=2; Mean=85.0"
        summary_calls = [
            item["function"]["name"]
            for body in observations[start:]
            for msg in body["messages"]
            for item in msg.get("tool_calls") or []
        ]
        assert summary_calls and all(
            name.endswith("sql_query") for name in summary_calls
        )
        print("Scripted model summary: count=2, mean=85, aggregate SQL projection", flush=True)
        code = answer.split("/confirm_ege ", 1)[1].split(".", 1)[0]
        request_count = len(observations)
        assert await send(sid, f"/confirm_ege {code}") == "Подтверждённые результаты перенесены."
        assert await send(sid, f"/confirm_ege {code}") != "Подтверждённые результаты перенесены."
        assert len(observations) == request_count
        print("Web confirmation: explicit command committed once without a model request", flush=True)

        source = BytesIO()
        note = PngImagePlugin.PngInfo()
        note.add_text("Comment", IMAGE_MARKER)
        Image.new("RGBA", (8, 4), (100, 30, 5, 110)).save(source, "PNG", pnginfo=note)
        raw = source.getvalue()
        assert IMAGE_MARKER.encode() in raw
        start = len(observations)
        document_request = f"CASE_DOCUMENTS Какие документы нужны? {PHONE} {PUBLIC_LINK}?ref={LINK_MARKER}"
        assert await send(sid, document_request) == f"Подать документы: {PUBLIC_LINK}"
        assert any("CASE_DOCUMENTS" in str(body["messages"]) for body in observations[start:])
        assert all(
            PHONE not in str(body["messages"]) and LINK_MARKER not in str(body["messages"])
            for body in observations[start:]
        )
        start = len(observations)
        rejected = await client.post(f"/chat/sessions/{sid}/messages", json={
            "content": "Покажи баллы ЕГЭ",
            "image": {"data": base64.b64encode(raw).decode(), "mime_type": "image/png"},
        })
        assert rejected.status_code == 422 and "только_баллы" in rejected.json()["detail"]
        assert len(observations) == start
        start = len(observations)
        assert (
            await send(
                sid,
                "CASE_IMAGE_WEB",
                image={
                    "data": base64.b64encode(raw).decode(),
                    "mime_type": "image/png",
                },
            )
            == "Synthetic reply"
        )
        web_payloads = observations[start:]
        sent = []

        async def fake_post(token, method, payload):
            assert method == "sendMessage"
            sent.append(payload)
            return {"ok": True}

        async def fake_download(token, file_id):
            return "fixture.png", raw

        start = len(observations)
        with (
            patch.object(telegram_service, "_post", fake_post),
            patch.object(
                telegram_service,
                "_download_file",
                fake_download,
            ),
        ):
            await telegram_service._handle_photo(
                "synthetic", "123", [{"file_id": "synthetic"}], "Покажи баллы ЕГЭ"
            )
            assert len(observations) == start
            assert "только_баллы" in sent.pop()["text"]
            await telegram_service._handle_update(
                "synthetic",
                {
                    "update_id": 1,
                    "message": {
                        "chat": {"id": 123, "type": "private"},
                        "photo": [{"file_id": "synthetic", "file_size": len(raw)}],
                        "caption": "CASE_IMAGE_TELEGRAM",
                    },
                },
            )
        assert sent == [
            {
                "chat_id": "123",
                "text": "Synthetic reply",
                "link_preview_options": {"is_disabled": True},
            }
        ]
        for payloads, caption in (
            (web_payloads, "CASE_IMAGE_WEB"),
            (observations[start:], "CASE_IMAGE_TELEGRAM"),
        ):
            messages = [
                message
                for body in payloads
                for message in body["messages"]
                if message["role"] == "user" and isinstance(message["content"], list)
            ]
            assert any(caption in str(message["content"]) for message in messages)
            images = [
                part["image_url"]["url"]
                for message in messages
                for part in message["content"]
                if part["type"] == "image_url"
            ]
            assert images
            for url in images:
                cooked = base64.b64decode(url.split(",", 1)[1])
                assert IMAGE_MARKER.encode() not in cooked
                with Image.open(BytesIO(cooked)) as image:
                    assert (
                        image.size == (8, 4)
                        and image.convert("RGBA").getpixel((0, 0))[3] == 110
                    )
        print(
            "Web and Telegram: native vision payload, caption and clean pixels received",
            flush=True,
        )

    assert not title_requests(observations)
    print("No auxiliary title request received with the current profile", flush=True)
    await hermes_manager.close_all()
    state = profile / "state.db"
    with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT role, content FROM messages ORDER BY id").fetchall()
    tool_rows = [content for role, content in rows if role == "tool"]
    assert tool_rows and any("Mathematics" in content for content in tool_rows)
    assert all(
        not any(marker in content for marker in (PRIVATE_ID, PERSON, BIRTH))
        for content in tool_rows
    )
    assert any(role == "user" and "CASE_EGE" in content for role, content in rows)
    assert any(role == "assistant" and content.endswith(PUBLIC_LINK) for role, content in rows)
    assert all(PHONE not in content and LINK_MARKER not in content for _, content in rows if content)
    for artifact in profile.rglob("*"):
        if artifact.is_file() and artifact.suffix != ".pyc":
            stored = artifact.read_bytes()
            assert IMAGE_MARKER.encode() not in stored and base64.b64encode(raw) not in stored
    with SessionLocal() as db:
        from sqlalchemy import text

        assert db.scalar(text("SELECT COUNT(*) FROM ege_scores")) == 3
        assert db.scalar(text("SELECT score FROM ege_scores WHERE candidate_id = :id"),
                         {"id": PRIVATE_ID}) == 90
    print(
        "state.db: user/assistant/tool saved, no identity in tool result or original image metadata in profile",
        flush=True,
    )


async def run(profile, sock):
    from app.db import Base, FisSessionLocal, engine
    from app.main import app
    from app.models import SyntheticEgeCandidate, SyntheticEgeResult

    Base.metadata.create_all(engine)
    with FisSessionLocal.begin() as db:
        db.add(
            SyntheticEgeCandidate(
                candidate_id=PRIVATE_ID,
                full_name=PERSON,
                date_of_birth=date.fromisoformat(BIRTH),
            )
        )
        db.add(
            SyntheticEgeResult(
                candidate_id=PRIVATE_ID, subject="Mathematics", year=2025, score=90
            )
        )
    # SQLite stands in for the isolated own database for this transport test.
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE applicants (id TEXT PRIMARY KEY, full_name TEXT, date_of_birth DATE)")
        db.exec_driver_sql(
            "CREATE TABLE ege_scores (id TEXT PRIMARY KEY, applicant_id TEXT, candidate_id TEXT, "
            "subject TEXT, year INTEGER, score INTEGER, UNIQUE(applicant_id, subject, year))"
        )
        db.exec_driver_sql("INSERT INTO ege_scores (score) VALUES (80), (90)")
    observations = []
    app.mount("/model-api", model_receiver(observations))
    app.router.routes.insert(0, app.router.routes.pop())
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=3)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started and not task.done():
            await asyncio.sleep(0.05)
        await exercise(
            f"http://127.0.0.1:{sock.getsockname()[1]}", profile, observations
        )
    finally:
        from app.hermes_client import hermes_manager

        await hermes_manager.close_all()
        server.should_exit = True
        await task
        from app.db import fis_engine, own_engine

        for db_engine in (engine, fis_engine, own_engine):
            db_engine.dispose()


if __name__ == "__main__":
    if sys.prefix == sys.base_prefix:
        sys.exit("Use the project virtual environment with the Hermes extra installed.")
    sys.path.insert(0, str(ROOT / "backend"))
    with TemporaryDirectory(dir=sys.prefix) as tmp, socket.socket() as sock:
        directory = Path(tmp)
        profile = directory / "profile"
        shutil.copytree(ROOT / "backend" / "hermes-profile", profile)
        shutil.copyfile(
            ROOT / "backend" / "app" / "chat_links.py",
            profile / "plugins" / "model-providers" / "custom" / "chat_links.py",
        )
        if "--baseline-titles" in sys.argv[1:]:
            config = profile / "config.yaml"
            config.write_text(
                config.read_text(encoding="utf-8").replace("    enabled: false\n", "", 1),
                encoding="utf-8",
            )
        launcher = Path(sys.executable).with_name(
            "hermes-acp.exe" if os.name == "nt" else "hermes-acp"
        )
        if not launcher.is_file():
            sys.exit("hermes-acp is missing from the selected virtual environment.")
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        env = {
            key: os.environ[key]
            for key in ("SYSTEMROOT", "WINDIR")
            if key in os.environ
        }
        env.update(
            {
                key: tmp
                for key in (
                    "HOME",
                    "USERPROFILE",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "TEMP",
                    "TMP",
                )
            }
        )
        env.update(
            HERMES_HOME=str(profile),
            HERMES_CWD=tmp,
            HERMES_COMMAND=f'"{launcher.as_posix()}"',
            HERMES_BASE_URL=f"http://127.0.0.1:{port}/model-api/v1",
            HERMES_MODEL="deepseek-v4.1-flash",
            HERMES_REASONING_EFFORT="low",
            OPENAI_API_KEY="synthetic-loopback-only",
            APP_ENV="development",
            MCP_PUBLIC_URL=f"http://127.0.0.1:{port}/mcp",
            DATABASE_URL="sqlite:///./verification.db",
            ACP_PROMPT_TIMEOUT_SECONDS="35",
            HERMES_SKIP_PRELOAD="1",
            HERMES_DISABLE_LAZY_INSTALLS="1",
            GIT_CEILING_DIRECTORIES=str(directory.parent),
            PATH=os.pathsep.join((str(launcher.parent), str(Path(env.get("SYSTEMROOT", "")) / "System32"))),
            PYTHONDONTWRITEBYTECODE="1",
        )
        if "--trace" in sys.argv[1:]:
            runner = directory / "diagnostic_acp.py"
            runner.write_text(
                "import faulthandler\nfrom pathlib import Path\n"
                "from acp_adapter.entry import main\n"
                "with Path('acp-trace').open('w') as trace:\n"
                "    faulthandler.dump_traceback_later(15, repeat=True, file=trace)\n"
                "    main()\n", encoding="utf-8",
            )
            env["HERMES_COMMAND"] = f'"{Path(sys.executable).as_posix()}" "{runner.as_posix()}"'
        with chdir(tmp), patch.dict(os.environ, env, clear=True):
            try:
                asyncio.run(run(profile, sock))
            finally:
                trace = directory / "acp-trace"
                if trace.is_file():
                    print(trace.read_text(encoding="utf-8"), file=sys.stderr)
