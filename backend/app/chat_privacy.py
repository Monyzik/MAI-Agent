"""Apply the documented chat minimization rules before handing input to ACP."""

import re

from app.chat_links import public_chat_links

_ADMISSION_DOCUMENTS = re.compile(r"\bдокумент\w*\b", re.IGNORECASE)
_PHONE_CONTEXT = re.compile(r"\b(позвон\w*|связаться|контакт\w*|номер\w*)\b", re.IGNORECASE)
_PHONE = re.compile(r"(?<!\w)(?:\+7|8)[ -]?(?:\(\d{3}\)|\d{3})[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\w)")
_PASSPORT_NUMBER = re.compile(
    r"(\bпаспорт(?:а)?(?:[ \t]+РФ)?(?:[ \t]+серия)?[ \t:№]+)"
    r"[0-9]{2}[ -]?[0-9]{2}[ -]?(?:(?:номер|№)[ \t:]*)?[0-9]{6}(?!\w)",
    re.IGNORECASE,
)
_SNILS_NUMBER = re.compile(
    r"(\b(?:снилс|snils)[ \t:№]+)[0-9]{3}[ -]?[0-9]{3}[ -]?[0-9]{3}[ -]?[0-9]{2}(?!\w)",
    re.IGNORECASE,
)
_SCORES = re.compile(r"\b(?:егэ|балл\w*)\b", re.IGNORECASE)
_CROPPED = re.compile(r"\bтолько_баллы\b", re.IGNORECASE)

SCORE_IMAGE_INSTRUCTION = (
    "Обрежьте фото до строк с предметами, годом и баллами. "
    "Скройте подпись и другие данные, затем отправьте фото с пометкой только_баллы."
)


def minimize_chat_input(text: str) -> str:
    if _ADMISSION_DOCUMENTS.search(text) and not _PHONE_CONTEXT.search(text):
        text = _PHONE.sub("[телефон скрыт]", text)
    text = _PASSPORT_NUMBER.sub(r"\1[номер паспорта скрыт]", text)
    text = _SNILS_NUMBER.sub(r"\1[СНИЛС скрыт]", text)
    return public_chat_links(text)


def needs_score_image_crop(text: str) -> bool:
    return bool(_SCORES.search(text) and not _CROPPED.search(text))
