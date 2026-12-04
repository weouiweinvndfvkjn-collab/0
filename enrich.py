"""Проверка владельцев через user-сессию: рейтинг и NFT-подарки.

Запросы идут последовательно с задержкой, результаты кэшируются. Обычные
подарки не учитываются. Владелец скрывается, если у него больше
`max_nft_gifts` коллекционных подарков или уровень рейтинга выше `max_level`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable, Mapping

from nft_parser import NftItem
from profiles import Profile, ProfileStore, filter_reason

logger = logging.getLogger("nft-filter-bot.enrich")

ProgressCallback = Callable[[int, int, str], Awaitable[None]]


@dataclass
class EnrichStats:
    """Что дала проверка текущей выдачи."""

    checked: int = 0
    hidden_nft: int = 0
    hidden_rating: int = 0
    unknown: int = 0


def filter_results(
    results: Iterable[NftItem],
    profiles: Mapping[str, Profile],
    max_nft_gifts: int,
    max_level: int,
) -> tuple[list[NftItem], EnrichStats]:
    """Убирает владельцев, которые не проходят по NFT-подаркам или рейтингу."""
    kept: list[NftItem] = []
    stats = EnrichStats()

    for item in results:
        stats.checked += 1
        profile = profiles.get(item.owner.casefold()) if item.owner else None
        reason = filter_reason(profile, max_nft_gifts, max_level)
        if reason == "nft":
            stats.hidden_nft += 1
            continue
        if reason == "rating":
            stats.hidden_rating += 1
            continue
        if profile is None or (
            profile.error and profile.nft_gifts is None and profile.level is None
        ):
            stats.unknown += 1
        kept.append(item)

    return kept, stats


class Enricher:
    """Последовательная проверка профилей с кэшем и задержкой."""

    def __init__(
        self,
        scanner: object,
        store: ProfileStore,
        ttl_seconds: float = 24 * 3600,
        error_ttl_seconds: float = 10 * 60,
        delay: float = 1.5,
        max_nft_gifts: int = 3,
        max_level: int = 2,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.scanner = scanner
        self.store = store
        self.ttl_seconds = float(ttl_seconds)
        self.error_ttl_seconds = float(error_ttl_seconds)
        self.delay = max(0.0, float(delay))
        self.max_nft_gifts = int(max_nft_gifts)
        self.max_level = int(max_level)
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.time
        self.last_error = ""

    @property
    def ready(self) -> bool:
        return bool(getattr(self.scanner, "ready", False))

    def needs_fetch(self, usernames: Iterable[str]) -> int:
        """Сколько владельцев придётся запросить (остальные есть в кэше)."""
        now = self._clock()
        return sum(
            1
            for username in usernames
            if self.store.get_fresh(
                username, self.ttl_seconds, self.error_ttl_seconds, now=now
            )
            is None
        )

    async def fetch_many(
        self,
        usernames: Iterable[str],
        progress: ProgressCallback | None = None,
    ) -> dict[str, Profile]:
        names = list(
            dict.fromkeys(
                name.strip().lstrip("@") for name in usernames if name and name.strip()
            )
        )
        total = len(names)
        result: dict[str, Profile] = {}
        dirty = False

        for index, username in enumerate(names, 1):
            key = username.casefold()
            profile = self.store.get_fresh(
                username,
                self.ttl_seconds,
                self.error_ttl_seconds,
                now=self._clock(),
            )
            fetched = False

            if profile is None:
                fetched = True
                try:
                    profile = await self._fetch_one(username)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - FloodWait и прочее
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "Останавливаю проверку профилей на @%s: %s", username, exc
                    )
                    if progress is not None:
                        await progress(index, total, username)
                    break

                if profile is not None:
                    self.store.set(profile)
                    dirty = True

            if profile is not None:
                result[key] = profile
            if progress is not None:
                await progress(index, total, username)
            if fetched and index < total:
                await self._sleep(self.delay)

        if dirty:
            try:
                await self.store.save()
            except OSError as exc:
                logger.warning("Не удалось сохранить кэш профилей: %s", exc)

        return result

    async def _fetch_one(self, username: str) -> Profile:
        previous = self.store.get(username)
        try:
            profile = await self.scanner.fetch(username)  # type: ignore[attr-defined]
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # FloodWait означает, что дальше запросы тоже упрутся в лимит.
            if type(exc).__name__ == "FloodWaitError":
                raise
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("Профиль @%s не проверен: %s", username, exc)
            if previous is not None:
                # Не теряем уже известные данные из-за разового сбоя.
                previous.error = self.last_error
                previous.checked_at = self._clock()
                return previous
            return Profile(
                username=username,
                checked_at=self._clock(),
                error=self.last_error,
            )

        self.last_error = ""
        if previous is not None:
            # Частичный ответ (например, не удалось посчитать подарки)
            # не должен стирать ранее полученные значения.
            if profile.nft_gifts is None:
                profile.nft_gifts = previous.nft_gifts
            if profile.level is None:
                profile.level = previous.level
            if profile.stars is None:
                profile.stars = previous.stars
            if profile.next_level_stars is None:
                profile.next_level_stars = previous.next_level_stars
        return profile

    async def close(self) -> None:
        close = getattr(self.scanner, "close", None)
        if close is not None:
            await close()
