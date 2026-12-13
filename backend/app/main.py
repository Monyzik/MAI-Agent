import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from app.config import get_settings
from app.db import engine
from app.hermes_client import hermes_manager
from app.hermes_isolation import forward_backend_mcp
from app.mcp_tools import mcp
from app.routers import chat
from app.safe_logging import SafeAccessFilter, log_event
from app.telegram_service import telegram_service

# uvicorn's default logging config covers only "uvicorn*" loggers; without an
# explicit root handler the app's INFO logs (Telegram polling, agent calls)
# are silently dropped. basicConfig is a no-op when handlers already exist.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Prevent httpx from logging full Telegram Bot API URLs containing the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logging.getLogger("uvicorn.access").addFilter(SafeAccessFilter())
logger = logging.getLogger(__name__)
settings = get_settings()
mcp_app = mcp.http_app()


@asynccontextmanager
async def private_mcp_socket():
    if not settings.mcp_bridge_socket:
        yield
        return
    path = Path(settings.mcp_bridge_socket)
    path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(forward_backend_mcp, path)
    try:
        os.chown(path, -1, path.parent.stat().st_gid)
        path.chmod(0o660)
        async with server:
            yield
    finally:
        server.close()
        await server.wait_closed()
        path.unlink(missing_ok=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env == "test":
        yield
        return
    async with mcp_app.lifespan(app), private_mcp_socket():
        await telegram_service.start()
        reaper = asyncio.create_task(hermes_manager.reap_idle(), name="mai-agent-hermes-reaper")
        try:
            yield
        finally:
            await telegram_service.stop()
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper
            await hermes_manager.close_all()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # FastAPI normally echoes the invalid input (including nested objects).
    return JSONResponse(
        {"detail": "Проверьте формат и обязательные поля запроса."}, status_code=422
    )


@app.middleware("http")
async def web_diagnostics(request: Request, call_next):
    if not request.url.path.startswith("/chat/"):
        return await call_next(request)
    try:
        response = await call_next(request)
    except SQLAlchemyError:
        response = JSONResponse({"detail": "База данных временно недоступна."}, status_code=503)
        reason = "database_error"
    except Exception:  # noqa: BLE001 - sanitize at the framework boundary
        # Do not let the ASGI server log request data from an unhandled exception.
        response = JSONResponse({"detail": "Не удалось обработать запрос."}, status_code=500)
        reason = "internal_error"
    else:
        reason = {
            422: "invalid_input",
            413: "image_too_large",
            503: "hermes_unavailable",
            502: "empty_response",
        }.get(response.status_code)
    status = response.status_code
    outcome = "error" if status >= 500 else "rejected" if status >= 400 else "success"
    log_event(
        logger,
        logging.WARNING if status >= 400 else logging.INFO,
        "web_request",
        channel="web",
        outcome=outcome,
        status_code=status,
        reason_code=reason or (f"http_{status}" if status >= 400 else None),
    )
    return response


app.include_router(chat.router)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", tags=["system"])
def readiness() -> dict[str, str]:
    migrations = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "alembic"))
    expected = set(migrations.get_heads())
    try:
        with engine.connect() as connection:
            current = set(MigrationContext.configure(connection).get_current_heads())
    except SQLAlchemyError as exc:
        log_event(
            logger,
            logging.ERROR,
            "readiness_check",
            channel="backend",
            outcome="error",
            reason_code="db_unavailable",
            status_code=503,
        )
        raise HTTPException(status_code=503, detail="Database is unavailable") from exc
    if current != expected:
        log_event(
            logger,
            logging.WARNING,
            "readiness_check",
            channel="backend",
            outcome="rejected",
            reason_code="migrations_pending",
            status_code=503,
        )
        raise HTTPException(status_code=503, detail="Database migrations are pending")
    return {"status": "ready"}


async def local_mcp_app(scope: Scope, receive: Receive, send: Send) -> None:
    peer = scope.get("client")
    if scope["type"] == "http" and (peer is None or peer[0] not in {"127.0.0.1", "::1"}):
        await Response(status_code=404)(scope, receive, send)
        return
    await mcp_app(scope, receive, send)


try:
    app.mount("/", local_mcp_app if (settings.mcp_loopback_only or settings.mcp_bridge_socket) else mcp_app)
except AttributeError:
    # FastMCP versions without HTTP mounting can still run the registered tools separately.
    pass
