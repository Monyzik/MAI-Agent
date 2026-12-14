"""Sessionless chat API: sessions are the only unit of user context.

The Hermes ACP layer (``hermes_manager``) is mocked; the database is real.
"""
import base64
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from app.db import SessionLocal
from app.hermes_client import hermes_manager, with_image_instruction
from app.models import AgentSession
from conftest import IMAGE_MARKER
from PIL import Image


def _mock_hermes(monkeypatch, hermes_session_id="hermes-abc-123"):
    """Install a scripted hermes_manager: start_session / prompt / history."""
    state = {"hermes_session_id": hermes_session_id, "closed": []}

    async def fake_start(session_id):
        return state["hermes_session_id"]

    async def fake_prompt(session_id, hermes_session_id, text, content_blocks=None):
        if content_blocks is not None:
            return f"answered-image:{content_blocks['mime_type']}", state["hermes_session_id"]
        return f"answered:{text}", state["hermes_session_id"]

    async def fake_history(session_id, hermes_session_id):
        if hermes_session_id is None:
            return []
        return [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "answered:first"},
        ]

    async def fake_close(session_id):
        state["closed"].append(session_id)

    monkeypatch.setattr(hermes_manager, "start_session", fake_start)
    monkeypatch.setattr(hermes_manager, "prompt", fake_prompt)
    monkeypatch.setattr(hermes_manager, "history", fake_history)
    monkeypatch.setattr(hermes_manager, "close_session", fake_close)
    return state


def test_create_session_returns_uuid_and_hermes_id(client, monkeypatch):
    _mock_hermes(monkeypatch)
    response = client.post("/chat/sessions", json={})
    assert response.status_code == 201
    body = response.json()
    UUID(body["id"])  # raises if not a UUID
    assert body["source"] == "web"
    assert body["hermes_session_id"] == "hermes-abc-123"


def test_get_session_and_404(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    got = client.get(f"/chat/sessions/{session_id}")
    assert got.status_code == 200
    assert got.json()["id"] == session_id
    assert client.get("/chat/sessions/00000000-0000-0000-0000-000000000000").status_code == 404


def test_send_message_replies_and_history_is_served(client, monkeypatch):
    _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]

    sent = client.post(
        f"/chat/sessions/{session_id}/messages", json={"content": "привет"}
    )
    assert sent.status_code == 200
    assert sent.json() == {"role": "assistant", "content": "answered:привет"}

    history = client.get(f"/chat/sessions/{session_id}/messages")
    assert history.status_code == 200
    assert history.json() == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answered:first"},
    ]


@pytest.mark.parametrize("image_format", ["PNG", "JPEG", "GIF", "WEBP"])
def test_send_message_with_image_passes_content_blocks(
    client, monkeypatch, image_with_metadata, image_format,
):
    _mock_hermes(monkeypatch)
    prompt = AsyncMock(return_value=("answered-image", "hermes-abc-123"))
    monkeypatch.setattr(hermes_manager, "prompt", prompt)
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    raw = image_with_metadata(image_format)
    mime = f"image/{image_format.lower()}"
    caption = "Describe this image"
    response = client.post(
        f"/chat/sessions/{session_id}/messages",
        json={"content": caption, "image": {"data": base64.b64encode(raw).decode(), "mime_type": mime}},
    )
    assert response.status_code == 200
    assert response.json()["content"] == "answered-image"
    assert prompt.call_args.args[2] == with_image_instruction(caption)
    block = prompt.call_args.kwargs["content_blocks"]
    actual = base64.b64decode(block["data"])
    assert block["mime_type"] == mime
    assert IMAGE_MARKER not in actual
    assert b"Photoshop 3.0" not in actual
    with Image.open(BytesIO(actual)) as image:
        image.load()
        assert image.format == image_format
        assert image.size == ((2, 3) if image_format in {"JPEG", "WEBP"} else (3, 2))
        assert not image.getexif()


def test_send_message_rejects_bad_image(client, monkeypatch, image_with_metadata):
    _mock_hermes(monkeypatch)
    prompt = AsyncMock()
    monkeypatch.setattr(hermes_manager, "prompt", prompt)
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    assert client.post(
        f"/chat/sessions/{session_id}/messages",
        json={"content": "x", "image": {"data": "AAAA", "mime_type": "text/plain"}},
    ).status_code == 422
    for raw, mime in [(b"broken", "image/png"), (image_with_metadata("PNG"), "image/jpeg")]:
        assert client.post(
            f"/chat/sessions/{session_id}/messages",
            json={"content": "x", "image": {"data": base64.b64encode(raw).decode(), "mime_type": mime}},
        ).status_code == 422
    assert client.post(
        f"/chat/sessions/{session_id}/messages",
        json={"content": "x", "image": {"data": "!!!not-base64!!!", "mime_type": "image/png"}},
    ).status_code == 422
    prompt.assert_not_awaited()


def test_web_public_links_canonicalized_in_response_and_history(client, monkeypatch):
    _mock_hermes(monkeypatch)
    public = "https://priem.mai.ru/base/score/"
    dirty = f"{public}?full_name=SYNTHETIC_PRIVATE#SYNTHETIC_PRIVATE"
    bad_path = f"{public}SYNTHETIC_PRIVATE"
    model_reply = f"{dirty} {bad_path}"
    expected = f"{public} [ссылка скрыта]"
    monkeypatch.setattr(hermes_manager, "prompt", AsyncMock(return_value=(model_reply, "hermes-abc-123")))
    monkeypatch.setattr(hermes_manager, "history", AsyncMock(return_value=[
        {"role": "assistant", "content": model_reply},
    ]))
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    route = f"/chat/sessions/{session_id}/messages"
    assert client.post(route, json={"content": "Where can I read this?"}).json()["content"] == expected
    assert client.get(route).json() == [{"role": "assistant", "content": expected}]


def test_public_link_forms_keep_admissions_path_and_strip_private_components():
    from app.chat_links import public_chat_links

    assert public_chat_links(
        "priem.mai.ru/base/apply/?private=marker "
        "//priem.mai.ru/orders/application/#marker "
        "https://mai.ru/abitur/priemDoc/ "
        "example.test/private?token=marker"
    ) == (
        "https://priem.mai.ru/base/apply/ "
        "https://priem.mai.ru/orders/application/ "
        "https://mai.ru/abitur/priemDoc/ "
        "[ссылка скрыта]"
    )


def test_phone_is_preserved_when_needed_for_contact_request():
    from app.chat_privacy import minimize_chat_input

    phone = "+7 (000) 123-45-67"
    contact_request = f"Можно ли позвонить на {phone} по вопросу о документах?"
    assert minimize_chat_input(contact_request) == contact_request
    assert minimize_chat_input(f"Какие документы нужны? Мой телефон {phone}") == (
        "Какие документы нужны? Мой телефон [телефон скрыт]"
    )


def test_web_masks_labeled_document_numbers_before_prompt(client, monkeypatch):
    _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]

    response = client.post(
        f"/chat/sessions/{session_id}/messages",
        json={"content": "Паспорт РФ: 00 00 № 000000. СНИЛС: 000-000-000 00. Номер заявки 0000000000."},
    )

    assert response.status_code == 200
    assert response.json()["content"] == (
        "answered:Паспорт РФ: [номер паспорта скрыт]. "
        "СНИЛС: [СНИЛС скрыт]. Номер заявки 0000000000."
    )


def test_delete_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    session_id = client.post("/chat/sessions", json={}).json()["id"]
    assert client.delete(f"/chat/sessions/{session_id}").status_code == 204
    assert client.get(f"/chat/sessions/{session_id}").status_code == 404
    assert state["closed"] == [session_id]


def test_web_cannot_access_telegram_session(client, monkeypatch):
    state = _mock_hermes(monkeypatch)
    with SessionLocal.begin() as db:
        session = AgentSession(source="telegram", external_id="42", hermes_session_id="synthetic")
        db.add(session)
        db.flush()
        session_id = session.id

    for payload in ({"source": "telegram", "external_id": "42"}, {"external_id": "42"}):
        assert client.post("/chat/sessions", json=payload).status_code == 422
    route = f"/chat/sessions/{session_id}"
    assert client.get(route).status_code == 404
    assert client.get(f"{route}/messages").status_code == 404
    assert client.post(f"{route}/messages", json={"content": "Synthetic"}).status_code == 404
    assert client.delete(route).status_code == 404
    assert not state["closed"]
    with SessionLocal() as db:
        assert db.get(AgentSession, session_id).source == "telegram"


def test_two_sessions_are_isolated(client, monkeypatch):
    seen = {"prompts": []}

    async def fake_start(session_id):
        return f"hermes-{session_id[:8]}"

    async def fake_prompt(session_id, hermes_session_id, text, content_blocks=None):
        seen["prompts"].append((session_id, text))
        return f"answer-{session_id[:8]}", hermes_session_id

    monkeypatch.setattr(hermes_manager, "start_session", fake_start)
    monkeypatch.setattr(hermes_manager, "prompt", fake_prompt)
    first = client.post("/chat/sessions", json={}).json()
    second = client.post("/chat/sessions", json={}).json()
    assert first["id"] != second["id"]
    client.post(f"/chat/sessions/{first['id']}/messages", json={"content": "a"})
    client.post(f"/chat/sessions/{second['id']}/messages", json={"content": "b"})
    assert [item[1] for item in seen["prompts"]] == ["a", "b"]
    # Each prompt went to its own session id — contexts cannot mix.
    assert len({item[0] for item in seen["prompts"]}) == 2


def test_image_instruction_is_prepended_for_prompts():
    text = with_image_instruction("опиши")
    assert text.startswith("К сообщению прикреплено изображение")
    assert text.endswith("опиши")
