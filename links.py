"""Ссылки на чат Telegram с предзаполненным текстом."""

from __future__ import annotations

from urllib.parse import quote

# Чтобы ссылка не упёрлась в лимит Telegram (4096 символов).
MAX_MESSAGE_LEN = 500


def build_chat_url(username: str, message: str = "") -> str:
    """https://t.me/user?text=Привет%20мир (пробелы — %20, переносы — %0A)."""
    username = (username or "").lstrip("@").strip()
    url = "https://t.me/" + quote(username, safe="")
    text = (message or "").strip()
    if text:
        url += "?text=" + quote(text, safe="")
    return url
