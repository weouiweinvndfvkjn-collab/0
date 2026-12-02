"""Хранение чёрного списка пользователей.

Формат файла — простой текст: по одному username на строку, `#` — комментарий.
Сравнение всегда регистронезависимое, `@` в начале игнорируется.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Iterable

HEADER = "# Черный список пользователей"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
_AT_RE = re.compile(r"@([A-Za-z0-9_]{3,32})")
_TG_RE = re.compile(r"(?:https?://)?(?:www\.)?t\.me/([A-Za-z0-9_]{3,32})", re.IGNORECASE)


def normalize_username(value: str) -> str | None:
    """Приводит `@User`, `https://t.me/User` или `User` к чистому username."""
    value = (value or "").strip()
    if not value:
        return None

    match = _AT_RE.search(value)
    if match:
        return match.group(1)

    match = _TG_RE.search(value)
    if match and match.group(1).lower() != "nft":
        return match.group(1)

    token = value.strip("@,;")
    if USERNAME_RE.match(token):
        return token
    return None


def parse_names(text: str) -> dict[str, str]:
    """Разбирает текст файла: ключ — username в нижнем регистре, значение — как записано."""
    names: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        username = normalize_username(line)
        if username:
            names.setdefault(username.casefold(), username)
    return names


def load_names(path: Path) -> dict[str, str]:
    """Читает файл чёрного списка."""
    if not path.exists():
        return {}
    return parse_names(path.read_text(encoding="utf-8-sig", errors="ignore"))


class Blacklist:
    """Чёрный список с сохранением на диск и атомарной записью."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._names: dict[str, str] = {}
        self._lock = asyncio.Lock()

    def load(self) -> int:
        self._names = load_names(self.path)
        return len(self._names)

    def __len__(self) -> int:
        return len(self._names)

    def __contains__(self, username: object) -> bool:
        if not isinstance(username, str):
            return False
        return username.lstrip("@").casefold() in self._names

    def search(self, query: str, limit: int = 20) -> list[str]:
        query = query.lstrip("@").casefold()
        if not query:
            return []
        found = [name for key, name in self._names.items() if query in key]
        found.sort(key=str.casefold)
        return found[:limit]

    def count(self, query: str) -> int:
        query = query.lstrip("@").casefold()
        if not query:
            return len(self._names)
        return sum(1 for key in self._names if query in key)

    def render(self) -> str:
        """Содержимое файла для записи на диск / отправки на GitHub."""
        return HEADER + "\n" + "\n".join(self._names.values()) + "\n"

    async def replace(self, text: str) -> tuple[list[str], list[str]]:
        """Полностью заменяет список содержимым файла. Возвращает (добавлены, удалены)."""
        new_names = parse_names(text)
        async with self._lock:
            added = [name for key, name in new_names.items() if key not in self._names]
            removed = [name for key, name in self._names.items() if key not in new_names]
            if added or removed:
                self._names = new_names
                await self._save()
            return added, removed

    async def add(self, values: Iterable[str]) -> tuple[list[str], list[str]]:
        """Добавляет пользователей. Возвращает (добавлены, уже были)."""
        added: list[str] = []
        skipped: list[str] = []
        async with self._lock:
            for value in values:
                username = normalize_username(value)
                if not username:
                    continue
                key = username.casefold()
                if key in self._names:
                    skipped.append(username)
                    continue
                self._names[key] = username
                added.append(username)
            if added:
                await self._save()
        return added, skipped

    async def remove(self, values: Iterable[str]) -> tuple[list[str], list[str]]:
        """Удаляет пользователей. Возвращает (удалены, не найдены)."""
        removed: list[str] = []
        missing: list[str] = []
        async with self._lock:
            for value in values:
                username = normalize_username(value)
                if not username:
                    continue
                key = username.casefold()
                if key in self._names:
                    removed.append(self._names.pop(key))
                else:
                    missing.append(username)
            if removed:
                await self._save()
        return removed, missing

    async def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = self.render()
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        await asyncio.to_thread(tmp_path.write_text, content, encoding="utf-8")
        await asyncio.to_thread(os.replace, tmp_path, self.path)
