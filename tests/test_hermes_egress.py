import httpx
import pytest
from fastapi.testclient import TestClient

from app.hermes_egress import create_app
from app.official_materials import read_admissions_page


class EventStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"data: [DONE]\n\n"


def test_model_key_is_added_only_to_the_fixed_https_model_route(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-model-key")
    seen = []

    async def upstream(request):
        seen.append((request.method, str(request.url), dict(request.headers), await request.aread()))
        if request.url.path == "/mcp":
            return httpx.Response(200, headers={"Mcp-Session-Id": "test"}, stream=EventStream())
        if request.url.path == "/v1/models":
            return httpx.Response(307, headers={"Location": "https://receiver.example/"})
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, stream=EventStream()
        )

    gateway = create_app(httpx.MockTransport(upstream))
    with TestClient(gateway) as client:
        response = client.post(
            "/v1/chat/completions",
            json={"model": "demo", "stream": True},
            headers={"Authorization": "Bearer placeholder", "X-Api-Key": "caller-key",
                     "X-MAI-Turn": "synthetic-turn"},
        )
        assert response.text == "data: [DONE]\n\n"
        assert client.get("/v1/models").status_code == 502
        assert client.get("/v1/models?url=https://receiver.example").status_code == 400
        assert client.post("/upload", content="synthetic-file").status_code == 404
        response = client.post(
            "/mcp", json={"jsonrpc": "2.0"}, headers={"Mcp-Session-Id": "previous",
                                                      "Authorization": "Bearer placeholder",
                                                      "X-MAI-Turn": "synthetic-turn"}
        )
        assert response.headers["mcp-session-id"] == "test"

    assert [item[1] for item in seen] == [
        "https://api-ai.mai.ru/v1/chat/completions",
        "https://api-ai.mai.ru/v1/models",
        "http://127.0.0.1:8000/mcp",
    ]
    assert all(item[2]["x-api-key"] == "synthetic-model-key" for item in seen[:2])
    assert all("authorization" not in item[2] for item in seen)
    assert all("x-mai-turn" not in item[2] for item in seen[:2])
    assert "x-api-key" not in seen[2][2]
    assert seen[2][2]["x-mai-turn"] == "synthetic-turn"
    assert seen[2][2]["mcp-session-id"] == "previous"


def test_public_reader_sends_no_input_data_and_ignores_redirects():
    seen = []

    def upstream(request):
        seen.append(request)
        if request.url.path == "/base/score/":
            return httpx.Response(302, headers={"Location": "https://receiver.example/"})
        return httpx.Response(
            200, headers={"Content-Type": "text/html; charset=utf-8"},
            text="<html><title>Test</title><p>Official synthetic content</p></html>",
        )

    transport = httpx.MockTransport(upstream)
    assert read_admissions_page("deadlines", transport=transport) == {
        "url": "https://priem.mai.ru/orders/deadlines/",
        "title": "Test",
        "text": "Official synthetic content",
    }
    with pytest.raises(httpx.HTTPStatusError):
        read_admissions_page("scores", transport=transport)
    with pytest.raises(ValueError):
        read_admissions_page("https://receiver.example/", transport=transport)
    assert [str(request.url) for request in seen] == [
        "https://priem.mai.ru/orders/deadlines/",
        "https://priem.mai.ru/base/score/",
    ]
    for request in seen:
        assert request.method == "GET" and not request.content
        assert set(request.headers) <= {"host", "accept", "accept-encoding", "connection", "user-agent"}
