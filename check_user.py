"""Проверить одного владельца без запуска бота.

Запуск из папки бота:

    .venv\\Scripts\\python check_user.py @username

Нужны TG_API_ID, TG_API_HASH и TG_SESSION в .env (см. README).
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from profiles import filter_reason, format_profile

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", encoding="utf-8")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


async def _check(username: str) -> None:
    from tg_user import UserScanner

    api_id = _env_int("TG_API_ID", 0)
    api_hash = os.getenv("TG_API_HASH", "").strip()
    session = os.getenv("TG_SESSION", "").strip()
    if not api_id or not api_hash or not session:
        print("Нужны TG_API_ID, TG_API_HASH и TG_SESSION в .env.")
        return

    scanner = UserScanner(api_id, api_hash, session)
    try:
        await scanner.connect()
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось подключиться к Telegram: {exc}")
        return
    try:
        profile = await scanner.fetch(username)
    finally:
        await scanner.close()

    max_nft = _env_int("ENRICH_MAX_NFT_GIFTS", 3)
    max_level = _env_int("ENRICH_MAX_LEVEL", 2)
    reason = filter_reason(profile, max_nft, max_level)

    print(f"Профиль: @{profile.username}")
    print(f"NFT-подарков: {profile.nft_gifts}")
    print(
        "Рейтинг: "
        f"уровень {profile.level}, "
        f"{profile.stars}/{profile.next_level_stars} звёзд"
    )
    print(f"Строка в выдаче: {format_profile(profile) or '—'}")
    if reason == "nft":
        print(f"Итог: СКРЫТЬ (NFT-подарков больше {max_nft})")
    elif reason == "rating":
        print(f"Итог: СКРЫТЬ (уровень рейтинга выше {max_level})")
    elif profile.error:
        print(f"Итог: оставить, но профиль не проверен: {profile.error}")
    else:
        print("Итог: показывать")


def main() -> None:
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print("Используй: check_user.py @username")
        sys.exit(1)
    username = sys.argv[1].strip().lstrip("@")
    try:
        asyncio.run(_check(username))
    except KeyboardInterrupt:
        print("\nОтменено.")


if __name__ == "__main__":
    main()
