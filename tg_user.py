"""User-клиент Telegram (Telethon): рейтинг и NFT-подарки владельца.

Telethon импортируется лениво: без `TG_API_ID`/`TG_API_HASH`/`TG_SESSION`
бот должен запускаться и работать как раньше, даже если пакет не установлен.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from profiles import Profile

logger = logging.getLogger("nft-filter-bot.tg")


class UserScanner:
    """Обёртка над Telethon для проверки чужих профилей."""

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        session_string: str,
        flood_sleep_threshold: int = 60,
    ) -> None:
        self.api_id = int(api_id)
        self.api_hash = api_hash.strip()
        self.session_string = session_string.strip()
        self.flood_sleep_threshold = int(flood_sleep_threshold)
        self._client: Any = None
        self.me_username = ""

    @property
    def ready(self) -> bool:
        return self._client is not None

    async def connect(self) -> Any:
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        client = TelegramClient(
            StringSession(self.session_string),
            self.api_id,
            self.api_hash,
            flood_sleep_threshold=self.flood_sleep_threshold,
        )
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise RuntimeError(
                "TG_SESSION не авторизована. Получи новую строку через login_user.py"
            )
        me = await client.get_me()
        self._client = client
        self.me_username = getattr(me, "username", None) or str(
            getattr(me, "id", "")
        )
        return me

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001 - при закрытии уже всё равно
                pass

    async def fetch(self, username: str) -> Profile:
        """Возвращает рейтинг и число коллекционных (NFT) подарков."""
        if self._client is None:
            raise RuntimeError("User-клиент не подключён")

        from telethon.tl.functions.users import GetFullUserRequest

        peer = await self._client.get_input_entity(username)
        full = await self._client(GetFullUserRequest(peer))

        rating = getattr(full, "stars_rating", None)
        nft_gifts = await self._count_nft_gifts(peer)

        return Profile(
            username=username.strip().lstrip("@"),
            nft_gifts=nft_gifts,
            level=getattr(rating, "level", None),
            stars=getattr(rating, "stars", None),
            next_level_stars=getattr(rating, "next_level_stars", None),
            checked_at=time.time(),
        )

    async def _count_nft_gifts(self, peer: Any) -> int | None:
        """Считает только коллекционные подарки (starGiftUnique).

        `payments.getSavedStarGifts` умеет исключать коллекционные подарки
        флагом `exclude_unique`. Поэтому количество NFT — это разница между
        полным числом подарков и числом обычных. Обычные подарки при этом
        отдельно не запрашиваются и в выдаче не участвуют.
        """
        try:
            total = await self._saved_count(peer, exclude_unique=None)
            regular = await self._saved_count(peer, exclude_unique=True)
        except Exception as exc:  # noqa: BLE001 - профиль может быть скрыт
            logger.warning("Не удалось посчитать NFT-подарки: %s", exc)
            return None

        if total is None or regular is None:
            return None
        nft = total - regular
        if nft < 0:
            return None
        return nft

    async def _saved_count(self, peer: Any, exclude_unique: bool | None) -> int:
        from telethon.tl.functions.payments import GetSavedStarGiftsRequest

        result = await self._client(
            GetSavedStarGiftsRequest(
                peer=peer,
                offset="",
                limit=1,
                exclude_unique=exclude_unique,
            )
        )
        return int(getattr(result, "count", 0) or 0)
