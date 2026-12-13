"""Render public admissions links without model-generated URL components."""

import re
from urllib.parse import urlsplit

_PUBLIC_PATHS = {
    "mai.ru": {"/", "/abitur/priemDoc/", "/abitur/priemElDoc/", "/abitur/priemPost/"},
    "priem.mai.ru": {
        "/",
        "/base/score/",
        "/base/apply/",
        "/base/offers/",
        "/base/tuition-fees/",
        "/orders/deadlines/",
        "/orders/application/",
        "/spec/apply/",
        "/spo/application/",
        "/calendar/",
    },
}
_URL = re.compile(
    r"(?:https?://|(?<![\w.@/])//)[^\s<>\"'\x60]+"
    r"|(?<![\w.@/])(?:www\.|(?:priem\.)?mai\.ru\b|"
    r"(?:[\w-]+\.)+[a-zа-я]{2,63}(?=[:/?#]))[^\s<>\"'\x60]*",
    re.IGNORECASE,
)


def public_chat_links(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        original = match.group()
        url = original.rstrip(".,;!?)]")
        suffix = original[len(url) :]
        try:
            if url.startswith("//"):
                url = "https:" + url
            parts = urlsplit(url if "://" in url else "https://" + url)
            host = parts.hostname
            path = parts.path.rstrip("/") + "/"
            canonical_host = "mai.ru" if host == "www.mai.ru" else host
            if parts.netloc.lower() == host and path in _PUBLIC_PATHS.get(canonical_host, ()):
                return f"https://{canonical_host}{path}{suffix}"
        except ValueError:
            pass
        return "[ссылка скрыта]" + suffix

    return _URL.sub(replace, text)
