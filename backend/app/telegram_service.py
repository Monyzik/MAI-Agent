"""Telegram channel: a thin relay from bot chats to Hermes sessions.

No user accounts exist: a Telegram chat id is only a mapping key to the
chat's agent session (``agent_sessions.external_id``). Text and photos go
to Hermes; the answer is sent back to the chat. Polling lives only here —
the Hermes gateway's Telegram polling is not used.
"""

import asyncio
import logging
import ssl
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy import update as sql_update
from sqlalchemy.orm import Session

from app.chat_images import ChatImageTooLarge, InvalidChatImage, prepare_chat_image
from app.chat_links import public_chat_links
from app.chat_privacy import SCORE_IMAGE_INSTRUCTION, minimize_chat_input, needs_score_image_crop
from app.config import get_settings
from app.db import SessionLocal
from app.hermes_client import (
    HermesUnavailableError,
    hermes_manager,
    with_image_instruction,
)
from app.models import AgentSession
from app.safe_logging import log_event
from app.telegram_checkpoint import read_checkpoint, save_checkpoint

logger = logging.getLogger(__name__)


def _telegram_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


class TelegramService:
    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        token = get_settings().telegram_bot_token
        if not token:
            log_event(
                logger,
                logging.INFO,
                "telegram_polling_start",
                channel="telegram",
                outcome="rejected",
                reason_code="token_not_configured",
            )
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll(token), name="mai-agent-telegram-polling")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _post(self, token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            timeout=60,
            verify=_telegram_ssl_context(),
        ) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{token}/{method}",
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            if not data.get("ok"):
                raise RuntimeError("Telegram API returned ok=false")
            return data

    async def _send(self, token: str, chat_id: str, text: str) -> None:
        text = public_chat_links(text)
        while text:
            end = min(len(text), 4000)
            if end < len(text):
                split = max(text.rfind("\n", 2000, end), text.rfind(" ", 2000, end))
                if split >= 0:
                    end = split + 1
            await self._post(
                token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": text[:end],
                    "link_preview_options": {"is_disabled": True},
                }
            )
            text = text[end:]

    async def _process_updates(
        self,
        token: str,
        bot_id: str,
        updates: list[dict[str, Any]],
        offset: int,
        failed_attempts: int,
    ) -> tuple[int, int]:
        for update in sorted(updates, key=lambda item: int(item["update_id"])):
            update_id = int(update["update_id"])
            if update_id < offset:
                continue
            if update_id != offset:
                failed_attempts = 0
            try:
                await self._handle_update(token, update)
            except Exception as exc:  # noqa: BLE001 - isolate polling failures without raw exceptions
                failed_attempts += 1
                log_event(
                    logger,
                    logging.WARNING,
                    "telegram_update_process",
                    channel="telegram",
                    outcome="error",
                    reason_code="telegram_api_failed"
                    if isinstance(exc, httpx.HTTPError)
                    else "update_failed",
                    status_code=exc.response.status_code
                    if isinstance(exc, httpx.HTTPStatusError)
                    else None,
                    update_id=update_id,
                    attempt=failed_attempts,
                )
                if failed_attempts < 3:
                    await asyncio.to_thread(save_checkpoint, bot_id, update_id, failed_attempts)
                    return update_id, failed_attempts
                log_event(
                    logger,
                    logging.ERROR,
                    "telegram_update_drop",
                    channel="telegram",
                    outcome="error",
                    reason_code="max_retries_exceeded",
                    update_id=update_id,
                    attempt=failed_attempts,
                )
            offset, failed_attempts = update_id + 1, 0
            await asyncio.to_thread(save_checkpoint, bot_id, offset, failed_attempts)
        return offset, failed_attempts

    async def _poll(self, token: str) -> None:
        bot_id = token.partition(":")[0]
        async with httpx.AsyncClient(
            timeout=get_settings().telegram_polling_timeout_seconds + 10,
            verify=_telegram_ssl_context(),
        ) as client:
            while not self._stop.is_set():
                try:
                    offset, failed_attempts = await asyncio.to_thread(read_checkpoint, bot_id)
                    response = await client.post(
                        f"https://api.telegram.org/bot{token}/getUpdates",
                        json={
                            "offset": offset,
                            "timeout": get_settings().telegram_polling_timeout_seconds,
                            "allowed_updates": ["message"],
                        },
                    )
                    response.raise_for_status()
                    data = response.json()
                    if not data.get("ok"):
                        log_event(
                            logger,
                            logging.ERROR,
                            "telegram_polling",
                            channel="telegram",
                            outcome="error",
                            reason_code="telegram_api_not_ok",
                        )
                        await asyncio.sleep(2)
                        continue
                    _, failed_attempts = await self._process_updates(
                        token, bot_id, data.get("result", []), offset, failed_attempts
                    )
                    if failed_attempts:
                        await asyncio.sleep(2)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate polling failures without raw exceptions
                    log_event(
                        logger,
                        logging.WARNING,
                        "telegram_polling",
                        channel="telegram",
                        outcome="error",
                        reason_code="telegram_api_failed"
                        if isinstance(exc, httpx.HTTPError)
                        else "update_failed",
                        status_code=exc.response.status_code
                        if isinstance(exc, httpx.HTTPStatusError)
                        else None,
                    )
                    await asyncio.sleep(3)

    # ── session mapping ────────────────────────────────────────────────────

    @staticmethod
    def _find_session(db: Session, chat_id: str) -> AgentSession | None:
        return db.scalar(
            select(AgentSession).where(
                AgentSession.source == "telegram",
                AgentSession.external_id == chat_id,
            )
        )

    async def _ensure_session(self, chat_id: str) -> tuple[str, str] | None:
        """Return (app_session_id, hermes_session_id) for the chat, creating
        them if needed. Returns None when Hermes is unavailable."""
        db = SessionLocal()
        try:
            session = self._find_session(db, chat_id)
            if session is None:
                session = AgentSession(source="telegram", external_id=chat_id)
                db.add(session)
                db.commit()
                db.refresh(session)
            if not session.hermes_session_id:
                try:
                    session.hermes_session_id = await hermes_manager.start_session(str(session.id))
                except HermesUnavailableError:
                    db.delete(session)
                    db.commit()
                    log_event(
                        logger,
                        logging.WARNING,
                        "telegram_session_start",
                        channel="telegram",
                        outcome="error",
                        reason_code="hermes_unavailable",
                    )
                    return None
                db.commit()
            return str(session.id), session.hermes_session_id
        finally:
            db.close()

    @staticmethod
    def _rebind_session(app_session_id: str, hermes_session_id: str) -> None:
        with SessionLocal() as db:
            db.execute(
                sql_update(AgentSession)
                .where(AgentSession.id == UUID(app_session_id))
                .values(hermes_session_id=hermes_session_id)
            )
            db.commit()

    # ── update handling ────────────────────────────────────────────────────

    async def _handle_update(self, token: str, update: dict[str, Any]) -> None:
        update_id = update.get("update_id")
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id", ""))
        if not chat_id:
            return
        if chat.get("type") != "private":
            await self._send(token, chat_id, "Откройте личный чат с ботом, чтобы обратиться к агенту.")
            return
        text = str(message.get("text", "")).strip()
        photos = message.get("photo") or []
        if photos:
            caption = str(message.get("caption", "")).strip()
            log_event(
                logger,
                logging.INFO,
                "telegram_update_received",
                channel="telegram",
                outcome="success",
                update_id=update_id,
                has_text=bool(caption),
                has_image=True,
                text_length=len(caption),
            )
            await self._handle_photo(token, chat_id, photos, caption)
            return
        if message.get("document"):
            log_event(
                logger,
                logging.INFO,
                "telegram_update_received",
                channel="telegram",
                outcome="rejected",
                reason_code="document_unsupported",
                update_id=update_id,
                has_text=False,
                has_image=False,
            )
            await self._send(token, chat_id, "Пока поддерживаются только текст и изображения.")
            return
        if not text:
            log_event(
                logger,
                logging.INFO,
                "telegram_update_received",
                channel="telegram",
                outcome="rejected",
                reason_code="missing_chat_or_text",
                update_id=update_id,
                has_text=bool(text),
                has_image=False,
            )
            return
        log_event(
            logger,
            logging.INFO,
            "telegram_update_received",
            channel="telegram",
            outcome="success",
            update_id=update_id,
            has_text=True,
            has_image=False,
            text_length=len(text),
        )

        if text.startswith("/start"):
            await self._start_chat(token, chat_id)
            return
        if text.startswith("/help"):
            await self._send(
                token,
                chat_id,
                "Команды:\n/start — начать работу\n/new — начать новый чат (с чистым контекстом)\n/help — эта справка\n\n"
                "Напишите вопрос текстом или отправьте фото — его проанализирует агент.",
            )
            return
        if text.startswith("/new"):
            await self._new_chat(token, chat_id)
            return
        await self._answer_user_message(token, chat_id, text)

    async def _start_chat(self, token: str, chat_id: str) -> None:
        db = SessionLocal()
        try:
            existed = self._find_session(db, chat_id) is not None
        finally:
            db.close()
        session_ids = await self._ensure_session(chat_id)
        if session_ids is None:
            await self._send(token, chat_id, "Агент временно недоступен: попробуйте позже.")
            return
        log_event(
            logger,
            logging.INFO,
            "telegram_command_start",
            channel="telegram",
            outcome="success",
        )
        if not existed:
            await self._send(
                token,
                chat_id,
                "Чат создан. Напишите вопрос — ответит агент МАИ.",
            )
        else:
            await self._send(token, chat_id, "MAI-Agent готов к работе. Напишите вопрос.")

    async def _new_chat(self, token: str, chat_id: str) -> None:
        with SessionLocal() as db:
            session = self._find_session(db, chat_id)
            if session is None:
                session = AgentSession(source="telegram", external_id=chat_id)
                db.add(session)
                db.commit()
                db.refresh(session)
            session_id = str(session.id)
            try:
                session.hermes_session_id = await hermes_manager.reset_session(session_id)
            except HermesUnavailableError:
                db.commit()
                log_event(
                    logger,
                    logging.WARNING,
                    "telegram_command_new",
                    channel="telegram",
                    outcome="error",
                    reason_code="hermes_unavailable",
                )
                await self._send(token, chat_id, "Агент временно недоступен. Попробуйте позже.")
                return
            db.commit()
        log_event(
            logger,
            logging.INFO,
            "telegram_command_new",
            channel="telegram",
            outcome="success",
        )
        await self._send(token, chat_id, "Новый чат начат. Напишите вопрос.")

    async def _download_file(self, token: str, file_id: str) -> tuple[str, bytes] | None:
        if not file_id:
            return None
        file_info = await self._post(token, "getFile", {"file_id": file_id})
        path = str(file_info.get("result", {}).get("file_path", "")).strip()
        if not path:
            return None
        async with httpx.AsyncClient(timeout=60, verify=_telegram_ssl_context()) as client:
            response = await client.get(f"https://api.telegram.org/file/bot{token}/{path}")
            response.raise_for_status()
            return path, response.content

    async def _handle_photo(
        self, token: str, chat_id: str, photos: list[dict[str, Any]], caption: str,
    ) -> None:
        if not chat_id or not photos:
            return
        if needs_score_image_crop(caption):
            await self._send(token, chat_id, SCORE_IMAGE_INSTRUCTION)
            return
        largest = max(photos, key=lambda item: int(item.get("file_size", 0)))
        if int(largest.get("file_size") or 0) > get_settings().max_image_size_bytes:
            log_event(
                logger,
                logging.INFO,
                "telegram_photo_validate",
                channel="telegram",
                outcome="rejected",
                reason_code="image_too_large",
                has_image=True,
            )
            await self._send(token, chat_id, "Изображение слишком большое.")
            return
        status_code = None
        try:
            downloaded = await self._download_file(token, str(largest.get("file_id", "")))
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            downloaded = None
        except (httpx.HTTPError, RuntimeError, ValueError):
            downloaded = None
        if downloaded is None:
            log_event(
                logger,
                logging.WARNING,
                "telegram_photo_download",
                channel="telegram",
                outcome="error",
                reason_code="photo_download_failed",
                status_code=status_code,
                has_image=True,
            )
            await self._send(token, chat_id, "Не удалось получить изображение.")
            return
        _, content = downloaded
        try:
            content_blocks = await asyncio.to_thread(
                prepare_chat_image, content, get_settings().max_image_size_bytes
            )
        except ChatImageTooLarge:
            log_event(
                logger,
                logging.INFO,
                "telegram_photo_validate",
                channel="telegram",
                outcome="rejected",
                reason_code="image_too_large",
            )
            await self._send(token, chat_id, "Изображение слишком большое.")
            return
        except InvalidChatImage:
            log_event(
                logger,
                logging.INFO,
                "telegram_photo_validate",
                channel="telegram",
                outcome="rejected",
                reason_code="unsupported_image_mime",
                has_image=True,
            )
            await self._send(token, chat_id, "Изображение повреждено или его формат не поддерживается.")
            return
        await self._answer_user_message(
            token,
            chat_id,
            caption or "Проанализируй прикрепленное изображение.",
            content_blocks=content_blocks,
        )

    async def _answer_user_message(
        self,
        token: str,
        chat_id: str,
        text: str,
        content_blocks: dict[str, str] | None = None,
    ) -> None:
        t0 = datetime.now(UTC)
        has_image = content_blocks is not None
        try:
            async with asyncio.timeout(get_settings().telegram_response_timeout_seconds):
                session_ids = await self._ensure_session(chat_id)
                if session_ids is None:
                    raise HermesUnavailableError("Telegram session unavailable")
                app_session_id, hermes_session_id = session_ids
                prompt_text = minimize_chat_input(text)
                if has_image:
                    prompt_text = with_image_instruction(prompt_text)
                response, used_hermes_session_id = await hermes_manager.prompt(
                    app_session_id,
                    hermes_session_id,
                    prompt_text,
                    content_blocks=content_blocks,
                    confirmation_actor=chat_id,
                )
        except (TimeoutError, HermesUnavailableError) as exc:
            duration_ms = int((datetime.now(UTC) - t0).total_seconds() * 1000)
            timed_out = isinstance(exc, TimeoutError)
            log_event(
                logger,
                logging.WARNING,
                "telegram_message_reply",
                channel="telegram",
                outcome="error",
                reason_code="response_timeout" if timed_out else "hermes_unavailable",
                has_text=True,
                has_image=has_image,
                text_length=len(text),
                duration_ms=duration_ms,
            )
            message = (
                "Агент не успел ответить. Попробуйте ещё раз."
                if timed_out
                else "Агент временно недоступен. Попробуйте позже."
            )
            await self._send(token, chat_id, message)
            return
        if used_hermes_session_id and used_hermes_session_id != hermes_session_id:
            self._rebind_session(app_session_id, used_hermes_session_id)
            log_event(
                logger,
                logging.INFO,
                "telegram_session_rebind",
                channel="telegram",
                outcome="success",
            )
        if not response:
            duration_ms = int((datetime.now(UTC) - t0).total_seconds() * 1000)
            log_event(
                logger,
                logging.WARNING,
                "telegram_message_reply",
                channel="telegram",
                outcome="error",
                reason_code="empty_agent_response",
                has_text=True,
                has_image=has_image,
                text_length=len(text),
                duration_ms=duration_ms,
            )
            await self._send(token, chat_id, "Hermes вернул пустой ответ.")
            return
        await self._send(token, chat_id, response)
        duration_ms = int((datetime.now(UTC) - t0).total_seconds() * 1000)
        log_event(
            logger,
            logging.INFO,
            "telegram_message_reply",
            channel="telegram",
            outcome="success",
            has_text=True,
            has_image=has_image,
            text_length=len(text),
            duration_ms=duration_ms,
        )


telegram_service = TelegramService()
