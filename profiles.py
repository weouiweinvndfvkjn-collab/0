"""Профили владельцев: кэш рейтинга и количества NFT-подарков.

Обычные подарки не считаем и не показываем — важны только коллекционные
(NFT) подарки. Если их больше лимита или звёздный рейтинг выше разрешённого
уровня, владелец скрывается из выдачи.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


@dataclass
class Profile:
    """То, что бот узнал о владельце через user-сессию Telegram."""

    username: str = ""
    # Количество именно коллекционных (NFT) подарков. None — не удалось узнать.
    nft_gifts: int | None = None
    level: int | None = None
    stars: int | None = None
    next_level_stars: int | None = None
    checked_at: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "nft_gifts": self.nft_gifts,
            "level": self.level,
            "stars": self.stars,
            "next_level_stars": self.next_level_stars,
            "checked_at": self.checked_at,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, raw: object) -> "Profile | None":
        if not isinstance(raw, dict):
            return None
        username = str(raw.get("username") or "").strip().lstrip("@")
        if not username:
            return None

        def number(name: str) -> int | None:
            value = raw.get(name)
            if value is None or value == "":
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        return cls(
            username=username,
            nft_gifts=number("nft_gifts"),
            level=number("level"),
            stars=number("stars"),
            next_level_stars=number("next_level_stars"),
            checked_at=float(raw.get("checked_at") or 0.0),
            error=str(raw.get("error") or ""),
        )


def filter_reason(
    profile: Profile | None, max_nft_gifts: int, max_level: int
) -> str | None:
    """Почему владельца нужно скрыть: `nft`, `rating` или None (показывать).

    Если данных нет (профиль не проверился), владельца не скрываем: иначе
    один сбой API вычистил бы всю выдачу.
    """
    if profile is None:
        return None
    if profile.nft_gifts is not None and profile.nft_gifts > max_nft_gifts:
        return "nft"
    if profile.level is not None and profile.level > max_level:
        return "rating"
    return None


def format_profile(profile: Profile | None) -> str:
    """Короткая приписка к строке NFT: `· 🎁 2 NFT · 🏅 238/5000 · ур. 1`."""
    if profile is None:
        return ""

    parts: list[str] = []
    if profile.nft_gifts is not None:
        parts.append(f"🎁 {profile.nft_gifts} NFT")
    if profile.level is not None:
        stars = profile.stars if profile.stars is not None else 0
        if profile.next_level_stars:
            parts.append(
                f"🏅 {stars}/{profile.next_level_stars} · ур. {profile.level}"
            )
        else:
            parts.append(f"🏅 {stars} · ур. {profile.level}")

    if profile.error:
        parts.append("❔")

    return (" · " + " · ".join(parts)) if parts else ""


class ProfileStore:
    """Кэш профилей в `data/profiles.json` с защитой от откатов и TTL."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, Profile] = {}
        self._dirty: set[str] = set()
        self._mtime = 0.0
        self._lock = asyncio.Lock()
        self.load()

    # --- чтение ---------------------------------------------------------- #

    def _disk_mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    @staticmethod
    def _parse(raw: object) -> dict[str, Profile]:
        profiles: object = raw
        if isinstance(raw, dict) and isinstance(raw.get("profiles"), dict):
            profiles = raw["profiles"]
        data: dict[str, Profile] = {}
        if not isinstance(profiles, dict):
            return data
        for key, value in profiles.items():
            profile = Profile.from_dict(value)
            if profile is None:
                continue
            data[str(key).casefold()] = profile
        return data

    def load(self) -> int:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        self._data = self._parse(raw)
        self._mtime = self._disk_mtime()
        self._dirty.clear()
        return len(self._data)

    def _maybe_reload(self) -> None:
        if self._dirty:
            # Свои несохранённые записи не затираем.
            return
        if self._disk_mtime() != self._mtime:
            self.load()

    def get(self, username: str) -> Profile | None:
        self._maybe_reload()
        return self._data.get((username or "").strip().lstrip("@").casefold())

    @staticmethod
    def is_fresh(
        profile: Profile,
        ttl_seconds: float,
        error_ttl_seconds: float = 600.0,
        now: float | None = None,
    ) -> bool:
        moment = time.time() if now is None else now
        age = moment - float(profile.checked_at or 0.0)
        if age < 0:
            return True
        limit = error_ttl_seconds if profile.error else ttl_seconds
        return age < limit

    def get_fresh(
        self,
        username: str,
        ttl_seconds: float,
        error_ttl_seconds: float = 600.0,
        now: float | None = None,
    ) -> Profile | None:
        profile = self.get(username)
        if profile is None:
            return None
        if self.is_fresh(profile, ttl_seconds, error_ttl_seconds, now=now):
            return profile
        return None

    def set(self, profile: Profile) -> None:
        key = (profile.username or "").strip().lstrip("@").casefold()
        if not key:
            return
        self._data[key] = profile
        self._dirty.add(key)

    def __len__(self) -> int:
        return len(self._data)

    # --- запись ---------------------------------------------------------- #

    async def save(self) -> None:
        async with self._lock:
            changed = {
                key: self._data[key] for key in self._dirty if key in self._data
            }
            await asyncio.to_thread(self._save, changed)
            self._dirty.difference_update(changed)

    def _save(self, changed: dict[str, Profile]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # Читаем файл заново: второй процесс мог успеть сохранить другие профили.
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        document = {
            key: profile.to_dict() for key, profile in self._parse(raw).items()
        }
        for key, profile in changed.items():
            document[key] = profile.to_dict()

        payload = json.dumps(
            {"version": SCHEMA_VERSION, "profiles": document},
            ensure_ascii=False,
            indent=2,
        )
        tmp_path = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)
        self._mtime = self._disk_mtime()
