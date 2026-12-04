"""Одноразовый вход в Telegram-аккаунт и печать `TG_SESSION`.

Запуск (из папки бота):

    .venv\\Scripts\\python login_user.py

Скрипт спросит номер телефона, код из Telegram и пароль 2FA (если включён),
а затем выведет строку `TG_SESSION=...`. Её нужно вставить в `.env`.
Саму строку никому не передавай: это полный доступ к аккаунту.

Важно: нужен вход по номеру обычного аккаунта, а не токен бота.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", encoding="utf-8")


def _env_int(name: str) -> int:
    try:
        return int(os.getenv(name, "0") or 0)
    except ValueError:
        return 0


async def _login(api_id: int, api_hash: str) -> None:
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        print("Не установлен telethon. Выполни:")
        print(r"  .venv\Scripts\python -m pip install -r requirements.txt")
        return

    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.start()
    me = await client.get_me()
    username = getattr(me, "username", None) or str(getattr(me, "id", ""))
    session_string = StringSession.save(client.session)
    await client.disconnect()

    print()
    print(f"Вошёл как @{username}")
    print("Вставь эту строку в .env (одной строкой, без пробелов):")
    print()
    print(f"TG_SESSION={session_string}")
    print()
    print("Никому не показывай эту строку — это полный доступ к аккаунту.")


def main() -> None:
    api_id = _env_int("TG_API_ID")
    api_hash = os.getenv("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        print("Сначала добавь в .env данные приложения с my.telegram.org:")
        print("  TG_API_ID=123456")
        print("  TG_API_HASH=0123456789abcdef0123456789abcdef")
        print()
        print("Где взять: https://my.telegram.org → API development tools.")
        sys.exit(1)

    try:
        asyncio.run(_login(api_id, api_hash))
    except KeyboardInterrupt:
        print("\nОтменено.")


if __name__ == "__main__":
    main()
