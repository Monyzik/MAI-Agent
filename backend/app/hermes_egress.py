"""Forward only the OpenAI-compatible and internal MCP API paths used by Hermes."""

import os
import ssl
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

MODEL_ORIGIN = "https://api-ai.mai.ru"
MCP_URL = "http://127.0.0.1:8000/mcp"
MCP_SOCKET = "/run/mai-mcp/backend.sock"
MCP_HEADERS = (
    "accept", "content-type", "mcp-protocol-version", "mcp-session-id", "last-event-id", "x-mai-turn",
)
RESPONSE_HEADERS = ("content-type", "content-encoding", "mcp-session-id", "retry-after")
MAX_MODEL_REQUEST_BYTES = 48 * 1024 * 1024


def create_app(transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        verify = ssl.create_default_context()
        if ca_bundle := os.environ.get("AI_API_CA_BUNDLE"):
            verify.load_verify_locations(cafile=ca_bundle)
        async with httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            verify=verify,
            timeout=httpx.Timeout(620, connect=10),
            transport=transport,
        ) as model_client, httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(620, connect=10),
            transport=transport or httpx.AsyncHTTPTransport(uds=MCP_SOCKET, trust_env=False),
        ) as mcp_client:
            app.state.model_client = model_client
            app.state.mcp_client = mcp_client
            yield

    app = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )

    async def relay(
        request: Request,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        content=None,
    ) -> StreamingResponse:
        if request.scope["query_string"]:
            raise HTTPException(400, "Query strings are unsupported")
        outgoing = client.build_request(request.method, url, headers=headers, content=content)
        try:
            upstream = await client.send(outgoing, stream=True)
        except httpx.RequestError as exc:
            raise HTTPException(502, "Upstream unavailable") from exc
        if 300 <= upstream.status_code < 400:
            await upstream.aclose()
            raise HTTPException(502, "Upstream redirects are disabled")

        async def chunks():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(
            chunks(),
            status_code=upstream.status_code,
            headers={name: upstream.headers[name] for name in RESPONSE_HEADERS if name in upstream.headers},
        )

    @app.post("/v1/chat/completions")
    @app.get("/v1/models")
    async def model(request: Request):
        headers = {"accept-encoding": "identity"}
        key = os.environ.get("LLM_API_KEY")
        if not key:
            raise HTTPException(503, "Model key is not configured")
        headers["x-api-key"] = key
        if request.method == "POST":
            if request.headers.get("content-type", "").partition(";")[0] != "application/json":
                raise HTTPException(415, "Expected JSON")
            headers["content-type"] = "application/json"
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > MAX_MODEL_REQUEST_BYTES:
                    raise HTTPException(413, "Model request is too large")
            return await relay(request, app.state.model_client,
                               f"{MODEL_ORIGIN}/v1/chat/completions", headers, bytes(body))
        return await relay(request, app.state.model_client, f"{MODEL_ORIGIN}/v1/models", headers)

    @app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
    async def mcp(request: Request):
        headers = {name: request.headers[name] for name in MCP_HEADERS if name in request.headers}
        body = request.stream() if request.method == "POST" else None
        return await relay(request, app.state.mcp_client, MCP_URL, headers, body)

    return app


app = create_app()
