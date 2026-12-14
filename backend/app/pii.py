"""Маскирование ПДн и защита от эксфильтрации перед внешней моделью."""

from __future__ import annotations

import re
from urllib.parse import urlparse

PHONE_RE = re.compile(
    r"(?<![\d+])(?:\+7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
SNILS_RE = re.compile(r"\b\d{3}[-\s]\d{3}[-\s]\d{3}[\s-]?\d{2}\b")
PASSPORT_RE = re.compile(
    r"\b\d{2}\s?\d{2}\s*(?:№|N|номер)?\s*\d{6}\b",
    re.IGNORECASE,
)
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")

MASK_PHONE = "[ТЕЛЕФОН]"
MASK_SNILS = "[СНИЛС]"
MASK_PASSPORT = "[ПАСПОРТ]"
ALLOWED_HOSTS = ("mai.ru", "priem.mai.ru")


def mask_pii(text: str) -> tuple[str, dict[str, int]]:
    """Заменяет телефоны, СНИЛС и паспорт на метки, возвращает статистику."""
    stats = {"phone": 0, "snils": 0, "passport": 0}
    for name, pattern, label in (
        ("phone", PHONE_RE, MASK_PHONE),
        ("snils", SNILS_RE, MASK_SNILS),
        ("passport", PASSPORT_RE, MASK_PASSPORT),
    ):
        text, count = pattern.subn(label, text)
        stats[name] = count
    return text, stats


def _allowed(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_HOSTS)


def sanitize_outgoing(text: str) -> tuple[str, dict[str, int]]:
    """Убирает внешние картинки и превращает внешние ссылки в текст."""
    stats = {"images": 0, "links": 0}

    def image(match: re.Match[str]) -> str:
        if _allowed(match.group(2)):
            return match.group(0)
        stats["images"] += 1
        return "[изображение скрыто]"

    def link(match: re.Match[str]) -> str:
        if _allowed(match.group(2)):
            return match.group(1) + " (" + match.group(2) + ")"
        stats["links"] += 1
        return match.group(1) + " (ссылка удалена)"

    text = IMAGE_RE.sub(image, text)
    text = LINK_RE.sub(link, text)
    return text, stats
