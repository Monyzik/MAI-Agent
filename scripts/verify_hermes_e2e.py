"""Run Hermes against synthetic loopback receivers and isolated test databases."""

import argparse
import asyncio
import base64
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import chdir, closing, contextmanager
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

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
HISTORY_MARKER = "syntheticrecallmarker"
SCORE_RESULT = {"results": [{"subject": "Mathematics", "year": 2025, "score": 90}]}
LOOKUP_ARGUMENTS = ["date_of_birth", "full_name"]


@contextmanager
def verification_databases(port):
    if port is None:
        yield {"DATABASE_URL": "sqlite:///./verification.db"}
        return

    import psycopg
    from psycopg import sql

    prefix = f"mai_verify_{uuid4().hex}"
    names = [f"{prefix}_{suffix}" for suffix in ("backend", "own", "fis")]
    created = []
    with psycopg.connect(host="127.0.0.1", port=port, dbname="postgres",
                         user="postgres", password="synthetic_task9", autocommit=True) as db:
        try:
            for name in names:
                db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                created.append(name)
            yield {
                "DATABASE_URL": f"postgresql+psycopg://postgres:synthetic_task9@127.0.0.1:{port}/{names[0]}",
                "OWN_DB_NAME": names[1],
                "FIS_DB_NAME": names[2],
            }
        finally:
            for name in reversed(created):
                db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def unwrap_tool(content):
    if isinstance(content, list):
        return {"content": content}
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


def image_urls_for_caption(observations, caption):
    images = []
    for body in observations:
        message = body["messages"][-1]
        content = message.get("content")
        if message["role"] != "user" or not isinstance(content, list):
            continue
        if any(caption in part.get("text", "") for part in content if part["type"] == "text"):
            images.extend(part["image_url"]["url"] for part in content if part["type"] == "image_url")
    return images


def assert_image_received(images, caption, mime, original):
    assert images, f"{caption}: current model request has no image"
    expected_format = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WEBP"}
    for url in images:
        header, encoded = url.split(",", 1)
        assert header == f"data:{mime};base64", f"{caption}: changed MIME type"
        image_bytes = base64.b64decode(encoded, validate=True)
        assert IMAGE_MARKER.encode() not in image_bytes, f"{caption}: source metadata reached model"
        if IMAGE_MARKER.encode() in original:
            assert image_bytes != original, f"{caption}: original reached model"
        with Image.open(BytesIO(image_bytes)) as image:
            assert image.format == expected_format[mime], f"{caption}: changed image format"
            assert image.size == (8, 4), f"{caption}: lost image dimensions"
            image.load()


def assert_minimized_history(rows):
    assert any(role == "user" and "CASE_EGE" in (content or "") for role, content, _ in rows)
    assert any(role == "assistant" and (content or "").endswith(PUBLIC_LINK) for role, content, _ in rows)
    assert any(PERSON in str(calls) and BIRTH in str(calls) for _, _, calls in rows)
    assert all(
        PHONE not in (content or "") and LINK_MARKER not in (content or "")
        for _, content, _ in rows
    ), "Synthetic phone or link metadata remained in history"
    results = [unwrap_tool(content) for role, content, _ in rows if role == "tool"]
    score_results = [result for result in results if "results" in result or "matches" in result]
    assert score_results and all(result == SCORE_RESULT for result in score_results), (
        "Saved lookup and read results must contain only scores"
    )
    match_results = [result for result in results if "match_count" in result]
    assert {"match_count": 0, "ambiguous": False} in match_results
    assert {"match_count": 2, "ambiguous": True} in match_results
    assert all(set(result) == {"match_count", "ambiguous"} for result in match_results)
    pages = [result for result in results if "candidates" in result]
    assert pages and all(
        all(set(candidate) == {"candidate_id"} for candidate in page["candidates"]) for page in pages
    ), "Saved registry page includes fields beyond the candidate ID"


def model_receiver(observations, comparison=False):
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
            if comparison and "CASE_LIST" in content:
                suffix = "list_synthetic_ege_candidates"
                args = {"limit": 1, "offset": 1}
            elif comparison and "CASE_READ" in content:
                suffix = "get_synthetic_ege_results"
                args = {"candidate_id": PRIVATE_ID}
            elif comparison and ("CASE_MISSING" in content or "CASE_AMBIGUOUS" in content):
                suffix = "search_synthetic_ege_results"
                args = {
                    "full_name": "Synthetic Ambiguous" if "CASE_AMBIGUOUS" in content else "Synthetic Missing",
                    "date_of_birth": BIRTH,
                }
            elif "CASE_EGE" in content:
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
                message["content"] = f"Count={row['n']}; Mean={float(row['mean'])}"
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


async def compare(profile, base, observations, expectation, auxiliary):
    from app.db import own_engine
    from app.hermes_client import hermes_manager
    from app.telegram_service import telegram_service

    protected = expectation == "protected"
    sent = []
    originals = []
    raw = b""
    filename = ""

    async def post(token, method, payload):
        if method == "getFile":
            assert payload == {"file_id": "synthetic"}
            return {"ok": True, "result": {"file_path": filename}}
        assert method == "sendMessage"
        sent.append(payload)
        return {"ok": True}

    async def get_file(client, url, **kwargs):
        assert url == f"https://api.telegram.org/file/botsynthetic/{filename}"
        print("Telegram download", filename.rsplit(".", 1)[-1],
              "metadata marker", IMAGE_MARKER.encode() in raw, flush=True)
        return httpx.Response(200, content=raw, request=httpx.Request("GET", url))

    def transfer_rows():
        with own_engine.connect() as db:
            return (
                db.exec_driver_sql("SELECT id, full_name, date_of_birth FROM applicants").all(),
                db.exec_driver_sql(
                    "SELECT id, applicant_id, candidate_id, subject, year, score "
                    "FROM ege_scores WHERE candidate_id IS NOT NULL"
                ).all(),
            )

    async with httpx.AsyncClient(base_url=base, timeout=45, trust_env=False) as client:
        async def create_route():
            # Each independent case gets a fresh session without filling the production process pool.
            await hermes_manager.close_all()
            session = await client.post("/chat/sessions", json={})
            session.raise_for_status()
            return f"/chat/sessions/{session.json()['id']}/messages"

        route = await create_route()

        async def send(content, image=None):
            payload = {"content": content}
            if image is not None:
                payload["image"] = image
            return await client.post(route, json=payload)

        if auxiliary == "title":
            (await send(f"CASE_EGE {PERSON}, {BIRTH}")).raise_for_status()
            for _ in range(100):
                if title_requests(observations):
                    break
                await asyncio.sleep(0.1)
            requests = title_requests(observations)
            if protected:
                assert not requests, "Unexpected model request for title generation"
            print("title requests", len(requests), "fields", [sorted(body) for body in requests],
                  "lookup markers", any(PERSON in str(body) and BIRTH in str(body) for body in requests),
                  flush=True)
            return

        if auxiliary in (None, "media"):
            start = len(observations)
            response = await send("CASE_TOOL_CATALOG")
            response.raise_for_status()
            assert response.json()["content"] == "Synthetic reply"
            catalogs = [
                {tool["function"]["name"] for tool in body["tools"]}
                for body in observations[start:] if body.get("tools")
            ]
            assert catalogs, "Hermes did not provide a tool catalog to the model"
            if protected:
                assert all("vision_analyze" not in catalog for catalog in catalogs)
                assert all(any(name.endswith("search_synthetic_ege_results") for name in catalog)
                           for catalog in catalogs)
            print("Model tool catalog:", sorted(catalogs[0]), flush=True)
        if auxiliary == "media":
            return

        if auxiliary == "history":
            for index in range(16):
                content = f"Compression fixture {index} {HISTORY_MARKER} " + "synthetic context " * 850
                (await send(content)).raise_for_status()
            start = len(observations)
            compact = await send("/compact")
            compact.raise_for_status()
            captured = observations[start:]
            compressed = [body for body in captured if not body.get("tools")
                          and body not in title_requests(captured)]
            counts = re.search(r"Context compressed: (\d+) -> (\d+) messages", compact.json()["content"])
            print("compression: request fields", [sorted(body) for body in compressed],
                  "marker", any(HISTORY_MARKER in str(body) for body in compressed),
                  "message counts", counts.groups() if counts else None, flush=True)
            assert compressed
            start = len(observations)
            (await send("Post-compression fixture")).raise_for_status()
            assert any(body.get("tools") for body in observations[start:])
            return

        if auxiliary != "attachments":
            for caption in (f"CASE_EGE {PERSON}, {BIRTH}", "CASE_SUMMARY", "CASE_LIST", "CASE_READ",
                            "CASE_MISSING Synthetic Missing", "CASE_AMBIGUOUS Synthetic Ambiguous",
                            f"CASE_DOCUMENTS Какие документы нужны? {PHONE} {PUBLIC_LINK}?ref={LINK_MARKER}"):
                case = caption.split()[0]
                route = await create_route()
                start = len(observations)
                response = await send(caption)
                response.raise_for_status()
                bodies = [body for body in observations[start:] if body.get("tools")]
                assert bodies, f"{case}: no conversation request captured"
                messages = [msg for body in bodies for msg in body["messages"]]
                last_user = max(index for index, msg in enumerate(bodies[-1]["messages"])
                                if msg["role"] == "user")
                turn = bodies[-1]["messages"][last_user + 1:]
                last_tool = next((msg for msg in reversed(turn) if msg["role"] == "tool"), None)
                last_call = next((msg for msg in reversed(turn) if msg.get("tool_calls")), {})
                args = sorted({key for call in last_call.get("tool_calls") or []
                               for key in json.loads(call["function"]["arguments"])})
                result = unwrap_tool(last_tool["content"]) if last_tool and case != "CASE_DOCUMENTS" else {}
                if case == "CASE_SUMMARY":
                    assert response.json()["content"] == "Count=2; Mean=85.0"
                if case in {"CASE_MISSING", "CASE_AMBIGUOUS"}:
                    assert args == LOOKUP_ARGUMENTS
                    assert result["match_count"] == (2 if case == "CASE_AMBIGUOUS" else 0)
                if protected:
                    if case == "CASE_EGE":
                        assert args == LOOKUP_ARGUMENTS and result == SCORE_RESULT
                    elif case == "CASE_READ":
                        assert args == ["candidate_id"] and result == SCORE_RESULT
                    elif case == "CASE_LIST":
                        assert args == ["limit", "offset"]
                        assert result == {
                            "total": 3, "limit": 1, "offset": 1,
                            "candidates": [{"candidate_id": "SYN-AMB-2"}],
                        }
                    elif case in {"CASE_MISSING", "CASE_AMBIGUOUS"}:
                        ambiguous = case == "CASE_AMBIGUOUS"
                        assert result == {"match_count": 2 if ambiguous else 0, "ambiguous": ambiguous}
                    elif case == "CASE_DOCUMENTS":
                        assert PHONE not in str(messages) and LINK_MARKER not in str(messages)
                        assert response.json()["content"] == f"Подать документы: {PUBLIC_LINK}"
                nested = {key: sorted(value[0]) for key, value in result.items()
                          if isinstance(value, list) and value and isinstance(value[0], dict)}
                print(case, "model fields", sorted(bodies[-1]), "arguments", args,
                      "tool fields", sorted(result), nested, "matches", result.get("match_count"),
                      "web fields", sorted(response.json()),
                      "request phone/link", PHONE in str(messages), LINK_MARKER in str(messages),
                      "response link/marker", PUBLIC_LINK in response.json()["content"],
                      LINK_MARKER in response.json()["content"], flush=True)

        with patch.object(telegram_service, "_post", post):
            if auxiliary != "attachments":
                start = len(observations)
                await telegram_service._handle_update("synthetic", {
                    "update_id": 1,
                    "message": {"chat": {"id": 123, "type": "private"}, "from": {"id": 123},
                                "text": f"CASE_DOCUMENTS Какие документы нужны? {PHONE} {PUBLIC_LINK}?ref={LINK_MARKER}"},
                })
                if protected:
                    assert sent == [{
                        "chat_id": "123", "text": f"Подать документы: {PUBLIC_LINK}",
                        "link_preview_options": {"is_disabled": True},
                    }]
                    assert len(observations) > start
                    assert all(PHONE not in str(body) and LINK_MARKER not in str(body)
                               for body in observations[start:])
                print("Telegram documents", sorted(sent[-1]), sent[-1].get("link_preview_options"),
                      "public link/marker", PUBLIC_LINK in sent[-1]["text"],
                      LINK_MARKER in sent[-1]["text"], flush=True)
            if protected and auxiliary != "attachments":
                for channel in ("web", "telegram"):
                    route = await create_route() if channel == "web" else None

                    async def transfer_message(content, channel=channel):
                        if channel == "web":
                            response = await send(content)
                            response.raise_for_status()
                            return response.json()["content"]
                        await telegram_service._handle_update("synthetic", {
                            "update_id": 2,
                            "message": {"chat": {"id": 125, "type": "private"},
                                        "from": {"id": 125}, "text": content},
                        })
                        return sent[-1]["text"]

                    def confirmation_code(reply):
                        return reply.split("/confirm_ege ", 1)[1].split(".", 1)[0]

                    search = f"CASE_EGE {PERSON}, {BIRTH}"
                    await transfer_message("CASE_AMBIGUOUS Synthetic Ambiguous")
                    assert transfer_rows() == ([], [])
                    reply = await transfer_message(search)
                    assert "/confirm_ege " in reply
                    assert transfer_rows() == ([], [])
                    await transfer_message("/cancel_ege")
                    await transfer_message(f"/confirm_ege {confirmation_code(reply)}")
                    assert transfer_rows() == ([], [])
                    reply = await transfer_message(search)
                    code = confirmation_code(reply)
                    start = len(observations)
                    assert await transfer_message(f"/confirm_ege {code}") == "Подтверждённые результаты перенесены."
                    assert len(observations) == start
                    confirmed_rows = transfer_rows()
                    [(applicant_id, name, birth)], [score_row] = confirmed_rows
                    score_id, linked_id, candidate_id, subject, year, score = score_row
                    assert applicant_id and score_id and linked_id == applicant_id
                    assert (name, str(birth), candidate_id, subject, year, score) == (
                        PERSON, BIRTH, PRIVATE_ID, "Mathematics", 2025, 90,
                    )
                    print(channel, "native transfer: ambiguous=0, cancel=0, confirmed=1", flush=True)
                    assert await transfer_message(f"/confirm_ege {code}") != "Подтверждённые результаты перенесены."
                    assert len(observations) == start
                    assert transfer_rows() == confirmed_rows
                    print(channel, "repeat: rows unchanged, model calls",
                          len(observations) - start, flush=True)
                    with own_engine.begin() as db:
                        db.exec_driver_sql("DELETE FROM ege_scores WHERE candidate_id IS NOT NULL")
                        db.exec_driver_sql("DELETE FROM applicants")
            for index, (extension, mime) in enumerate((
                ("png", "image/png"), ("jpg", "image/jpeg"), ("gif", "image/gif"),
                ("webp", "image/webp"), ("bad.png", "image/png"),
            )):
                route = await create_route()
                source = BytesIO()
                filename = f"fixture.{extension}"
                if extension == "png":
                    metadata = PngImagePlugin.PngInfo()
                    metadata.add_text("Comment", IMAGE_MARKER)
                    Image.new("RGB", (8, 4)).save(source, "PNG", pnginfo=metadata)
                elif extension == "jpg":
                    exif = Image.Exif()
                    exif[270] = IMAGE_MARKER
                    Image.new("RGB", (8, 4)).save(source, "JPEG", exif=exif)
                elif extension in {"gif", "webp"}:
                    Image.new("RGB", (8, 4)).save(source, extension.upper())
                raw = source.getvalue() or b"invalid image"
                encoded = base64.b64encode(raw).decode()
                if extension in {"png", "jpg"}:
                    assert IMAGE_MARKER.encode() in raw
                    originals.append(encoded.encode())
                for channel in ("web", "telegram"):
                    start = len(observations)
                    caption = f"CASE_IMAGE_{channel}_{extension}"
                    malformed = extension == "bad.png"
                    if channel == "web":
                        response = await send(caption, {"data": encoded, "mime_type": mime})
                        output = (response.status_code, sorted(response.json()))
                        if protected and malformed:
                            assert response.status_code == 422
                            assert response.json() == {"detail": "Invalid or unsupported image"}
                        elif protected:
                            assert response.status_code == 200 and response.json()["content"] == "Synthetic reply"
                    else:
                        chat_id = 200 + index
                        sent_start = len(sent)
                        with patch.object(httpx.AsyncClient, "get", get_file):
                            await telegram_service._handle_update("synthetic", {
                                "update_id": 10 + index,
                                "message": {
                                    "chat": {"id": chat_id, "type": "private"},
                                    "from": {"id": chat_id},
                                    "photo": [{"file_id": "synthetic", "file_size": len(raw)}],
                                    "caption": caption,
                                },
                            })
                        new_messages = sent[sent_start:]
                        output = [(sorted(msg), msg.get("link_preview_options")) for msg in new_messages]
                        if protected:
                            expected_text = (
                                "Изображение повреждено или его формат не поддерживается."
                                if malformed else "Synthetic reply"
                            )
                            assert new_messages == [{
                                "chat_id": str(chat_id), "text": expected_text,
                                "link_preview_options": {"is_disabled": True},
                            }], caption
                    captured = observations[start:]
                    images = image_urls_for_caption(captured, caption)
                    if protected and malformed:
                        assert not captured, f"{caption}: malformed input reached the model"
                    elif protected:
                        assert_image_received(images, caption, mime, raw)
                    print(channel, extension, "output", output, "model calls", len(captured),
                          "images", [url.split(";", 1)[0] for url in images], flush=True)

    await hermes_manager.close_all()
    state = profile / "state.db"
    with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT role, content, tool_calls FROM messages ORDER BY id").fetchall()
    if protected and auxiliary != "attachments":
        assert_minimized_history(rows)
    print("state roles", sorted({row[0] for row in rows}), "lookup args",
          any(PERSON in str(row[2]) and BIRTH in str(row[2]) for row in rows),
          "tool identity", any(PRIVATE_ID in str(row[1]) for row in rows if row[0] == "tool"),
          "phone/link marker", PHONE in str(rows), LINK_MARKER in str(rows), flush=True)
    image_metadata = False
    original_image = False
    for path in profile.rglob("*"):
        if path.is_file() and path.suffix != ".pyc":
            stored = path.read_bytes()
            image_metadata |= IMAGE_MARKER.encode() in stored
            original_image |= any(source in stored for source in originals)
    if protected:
        assert not image_metadata and not original_image, "Source image data remained in the profile"
        assert not title_requests(observations), "Unexpected model request for title generation"
    print("profile image metadata marker", image_metadata, "original PNG/JPEG base64", original_image,
          "title request fields", [sorted(body) for body in title_requests(observations)], flush=True)


async def run(profile, sock, expectation=None, auxiliary=None):
    from app.db import Base, FisSessionLocal, engine, fis_engine, own_engine
    from app.main import app
    from app.models import AgentSession, SyntheticEgeCandidate, SyntheticEgeResult

    AgentSession.__table__.create(engine)
    Base.metadata.create_all(fis_engine, tables=[
        SyntheticEgeCandidate.__table__, SyntheticEgeResult.__table__,
    ])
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
        if expectation:
            for index in (1, 2):
                db.add(SyntheticEgeCandidate(
                    candidate_id=f"SYN-AMB-{index}", full_name="Synthetic Ambiguous",
                    date_of_birth=date.fromisoformat(BIRTH),
                ))
                db.add(SyntheticEgeResult(
                    candidate_id=f"SYN-AMB-{index}", subject="Mathematics", year=2025, score=90,
                ))
    with own_engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE applicants (id TEXT PRIMARY KEY, full_name TEXT, date_of_birth DATE)")
        db.exec_driver_sql(
            "CREATE TABLE ege_scores (id TEXT PRIMARY KEY, applicant_id TEXT, candidate_id TEXT, "
            "subject TEXT, year INTEGER, score INTEGER, UNIQUE(applicant_id, subject, year))"
        )
        db.exec_driver_sql("INSERT INTO ege_scores (id, score) VALUES ('summary-80', 80), ('summary-90', 90)")
    observations = []
    app.mount("/model-api", model_receiver(observations, comparison=bool(expectation)))
    app.router.routes.insert(0, app.router.routes.pop())
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=3)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started and not task.done():
            await asyncio.sleep(0.05)
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        if expectation:
            await compare(profile, base, observations, expectation, auxiliary)
        else:
            await exercise(base, profile, observations)
    finally:
        from app.hermes_client import hermes_manager

        await hermes_manager.close_all()
        server.should_exit = True
        await task
        for db_engine in (engine, fis_engine, own_engine):
            db_engine.dispose()


if __name__ == "__main__":
    if sys.prefix == sys.base_prefix:
        sys.exit("Use the project virtual environment with the Hermes extra installed.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-ref", help="Run comparison scenarios against this Git commit")
    parser.add_argument(
        "--expect", choices=("baseline", "protected"),
        help="Observe baseline behavior or enforce the protections in the selected backend and profile",
    )
    parser.add_argument("--baseline-titles", action="store_true")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--postgres-port", type=int, help="Port of isolated task verification PostgreSQL")
    parser.add_argument(
        "--auxiliary", nargs="?", const="history", choices=("history", "media", "attachments", "title"),
    )
    args = parser.parse_args()
    if args.compare_ref and not args.expect:
        parser.error("--compare-ref requires --expect")
    if args.expect == "baseline" and not args.compare_ref:
        parser.error("--expect baseline requires --compare-ref")
    if args.expect and args.baseline_titles:
        parser.error("--baseline-titles is only supported by the original smoke test")
    if args.auxiliary and not args.expect:
        parser.error("--auxiliary requires --expect")
    with TemporaryDirectory(dir=sys.prefix) as tmp, socket.socket() as sock:
        directory = Path(tmp)
        backend = ROOT / "backend"
        if args.compare_ref:
            sha = subprocess.check_output(
                ["git", "rev-parse", "--verify", "--end-of-options", f"{args.compare_ref}^{{commit}}"],
                cwd=ROOT, text=True,
            ).strip()
            archive = subprocess.check_output(
                ["git", "archive", sha, "backend/app", "backend/hermes-profile"], cwd=ROOT
            )
            with tarfile.open(fileobj=BytesIO(archive)) as source:
                source.extractall(directory, filter="data")
            backend = directory / "backend"
            print("Comparing committed backend and profile:", sha, flush=True)
        sys.path.insert(0, str(backend))
        profile = directory / "profile"
        shutil.copytree(backend / "hermes-profile", profile)
        (profile / ".env").write_text("OPENAI_API_KEY=synthetic-loopback-only\n", encoding="utf-8")
        links_module = backend / "app" / "chat_links.py"
        provider_directory = profile / "plugins" / "model-providers" / "custom"
        if links_module.is_file() and provider_directory.is_dir():
            shutil.copyfile(links_module, provider_directory / "chat_links.py")
        if args.baseline_titles:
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
            ACP_PROMPT_TIMEOUT_SECONDS="35",
            HERMES_SKIP_PRELOAD="1",
            HERMES_DISABLE_LAZY_INSTALLS="1",
            GIT_CEILING_DIRECTORIES=str(directory.parent),
            PATH=os.pathsep.join((str(launcher.parent), str(Path(env.get("SYSTEMROOT", "")) / "System32"))),
            PYTHONDONTWRITEBYTECODE="1",
        )
        if args.trace:
            runner = directory / "diagnostic_acp.py"
            runner.write_text(
                "import faulthandler\nfrom pathlib import Path\n"
                "from acp_adapter.entry import main\n"
                "with Path('acp-trace').open('w') as trace:\n"
                "    faulthandler.dump_traceback_later(15, repeat=True, file=trace)\n"
                "    main()\n", encoding="utf-8",
            )
            env["HERMES_COMMAND"] = f'"{Path(sys.executable).as_posix()}" "{runner.as_posix()}"'
        with verification_databases(args.postgres_port) as databases, chdir(tmp), patch.dict(
            os.environ, env | databases, clear=True
        ):
            try:
                asyncio.run(run(profile, sock, expectation=args.expect, auxiliary=args.auxiliary))
            finally:
                trace = directory / "acp-trace"
                if trace.is_file():
                    print(trace.read_text(encoding="utf-8"), file=sys.stderr)
    if args.expect == "baseline":
        print("Baseline observations collected. Run --expect protected for acceptance.", flush=True)
    elif args.expect == "protected":
        print("Protected checks passed:", args.auxiliary or "catalog, data, attachments, and history", flush=True)
