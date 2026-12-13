"""Loopback-only test stack data, served under the production DNS names in Compose."""

import base64
import json
from asyncio import sleep
from io import BytesIO

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from PIL import Image

app = FastAPI()
MODEL_KEY = "synthetic-model-key"
BOT_TOKEN = "123456:synthetic-bot-token"
TEXT_REPLY = "Синтетический текстовый ответ."
WEB_IMAGE_SIZE = (32, 24)
TELEGRAM_IMAGE_SIZE = (24, 32)
observations = {"tools": [], "images": [], "model": 0, "public": [], "telegram": [], "receiver": 0}


def fixture_png(size: tuple[int, int]) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, (0, 40, 100)).save(buffer, format="PNG")
    return buffer.getvalue()


@app.get("/observations")
async def results():
    return observations


@app.get("/v1/models")
async def models(request: Request):
    assert request.headers.get("x-api-key") == MODEL_KEY
    return {"object": "list", "data": [{"id": "deepseek-v4.1-flash", "object": "model"}]}


@app.post("/v1/chat/completions")
async def completions(request: Request):
    assert request.headers.get("x-api-key") == MODEL_KEY
    assert "authorization" not in request.headers
    body = await request.json()
    observations["model"] += 1
    if body["model"] == "test-redirect":
        return RedirectResponse("https://test-receiver/received", 307)

    tools = sorted(tool["function"]["name"] for tool in body.get("tools") or [])
    if tools:
        observations["tools"] = tools
    messages = body["messages"]
    last = messages[-1]
    content = last.get("content") or ""
    for entry in messages:
        parts = entry.get("content")
        if not isinstance(parts, list):
            continue
        for item in parts:
            if item.get("type") != "image_url":
                continue
            url = item["image_url"]["url"]
            if url.startswith("data:image/"):
                with Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
                    size = list(image.size)
                if size not in observations["images"]:
                    observations["images"].append(size)
    message = {"role": "assistant", "content": TEXT_REPLY}
    tool_cases = {
        "TEST_PUBLIC": ("read_mai_admissions_page", {"page": "deadlines"}),
        "TEST_SQL": ("sql_query", {"sql": "SELECT 29 AS synthetic_value", "limit": 1}),
        "TEST_FIS": ("list_synthetic_ege_candidates", {"limit": 1}),
    }
    if isinstance(content, str) and content in tool_cases:
        suffix, arguments = tool_cases[content]
        tool = next((name for name in tools if name.endswith(suffix)), None)
        assert tool is not None, tools
        message = {"role": "assistant", "tool_calls": [{
            "id": f"call_{suffix}", "type": "function",
            "function": {"name": tool, "arguments": json.dumps(arguments)},
        }]}
    elif last["role"] == "tool":
        tool_result = str(content)
        if "TEST_ADMISSIONS_TEXT" in tool_result:
            message["content"] = "Сроки прочитаны из синтетической страницы."
        elif "synthetic_value" in tool_result and "29" in tool_result:
            message["content"] = "SQL вернул синтетическое значение 29."
        elif "SYN-1001" in tool_result:
            message["content"] = "Реестр вернул синтетическую запись."
    finish = "tool_calls" if "tool_calls" in message else "stop"
    common = {"id": "chatcmpl-test", "created": 1796724000, "model": body["model"]}
    if body.get("stream"):
        if "tool_calls" in message:
            message["tool_calls"][0]["index"] = 0

        async def events():
            for delta, reason in ((message, None), ({}, finish)):
                data = {**common, "object": "chat.completion.chunk", "choices": [
                    {"index": 0, "delta": delta, "finish_reason": reason}
                ]}
                yield f"data: {json.dumps(data)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")
    return {**common, "object": "chat.completion", "choices": [
        {"index": 0, "message": message, "finish_reason": finish}
    ]}


@app.get("/orders/deadlines/")
async def admissions(request: Request):
    assert request.url.hostname == "priem.mai.ru"
    assert not request.url.query and not await request.body()
    assert "authorization" not in request.headers and "x-api-key" not in request.headers
    assert "cookie" not in request.headers
    observations["public"].append(request.url.path)
    return HTMLResponse("<title>Московский авиационный институт</title><p>TEST_ADMISSIONS_TEXT</p>")


@app.post("/bot{token}/{method}")
async def telegram(token: str, method: str, request: Request):
    assert token == BOT_TOKEN
    payload = await request.json()
    if method == "getUpdates":
        updates = [
            {"update_id": 1, "message": {"chat": {"id": 100, "type": "private"}, "text": "TEST_TELEGRAM_TEXT"}},
            {"update_id": 2, "message": {"chat": {"id": 100, "type": "private"}, "caption": "TEST_TELEGRAM_IMAGE",
                                        "photo": [{"file_id": "test",
                                                   "file_size": len(fixture_png(TELEGRAM_IMAGE_SIZE))}]}},
        ]
        result = [update for update in updates if update["update_id"] >= payload["offset"]]
        if not result:
            await sleep(0.5)
        return {"ok": True, "result": result}
    if method == "getFile":
        return {"ok": True, "result": {"file_path": "photos/test.png"}}
    assert payload.get("link_preview_options") == {"is_disabled": True}
    observations["telegram"].append([method, sorted(payload), payload.get("text") == TEXT_REPLY])
    return {"ok": True, "result": {}}


@app.get("/file/bot{token}/photos/test.png")
async def telegram_photo(token: str):
    assert token == BOT_TOKEN
    return Response(fixture_png(TELEGRAM_IMAGE_SIZE), media_type="image/png")


@app.api_route("/received", methods=["GET", "POST", "PUT"])
async def receiver():
    observations["receiver"] += 1
    return {"ok": True}
