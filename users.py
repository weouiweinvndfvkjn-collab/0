"""Справочник username → user_id.

Bot API не умеет отправлять сообщение по @username: нужен числовой chat_id.
Поэтому запоминаем всех, кто хотя бы раз писал боту или нажимал кнопку.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path


class UserDirectory:
    """username'ы пользователей и их id, с сохранением в JSON."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._data: dict[int, dict[str, object]] = {}
        self.load()

    # --- чтение ---------------------------------------------------------- #

    def _read(self) -> dict[int, dict[str, object]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        users = raw.get("users") if isinstance(raw, dict) else None
        data: dict[int, dict[str, object]] = {}
        if isinstance(users, dict):
            for key, value in users.items():
                try:
                    user_id = int(key)
                except (TypeError, ValueError):
                    continue
                if not isinstance(value, dict):
                    continue
                username = str(value.get("username") or "").lstrip("@").strip()
                if not username:
                    continue
                data[user_id] = {
                    "username": username,
                    "name": str(value.get("name") or ""),
                    "updated": int(value.get("updated") or 0),
                }
        return data

    def load(self) -> int:
        self._data = self._read()
        return len(self._data)

    def remember(self, user_id: int, username: str, full_name: str = "") -> bool:
        """Запоминает пользователя. True — если что-то изменилось."""
        username = (username or "").lstrip("@").strip()
        if not username:
            return False
        old = self._data.get(user_id)
        if (
            old is not None
            and str(old.get("username", "")).casefold() == username.casefold()
            and str(old.get("name", "")) == (full_name or "")
        ):
            return False
        self._data[user_id] = {
            "username": username,
            "name": full_name or "",
            "updated": int(time.time()),
        }
        return True

    def find(self, value: str) -> tuple[int, str] | None:
        """Ищет получателя по @username или числовому id."""
        value = (value or "").strip()
        if not value:
            return None

        found = self._find_local(value)
        if found is not None:
            return found

        # Другой процесс мог записать пользователя после нашего старта.
        # Дополняем память данными с диска, не затирая свои свежие записи.
        for user_id, record in self._read().items():
            self._data.setdefault(user_id, record)
        return self._find_local(value)

    def _find_local(self, value: str) -> tuple[int, str] | None:
        if value.isdigit():
            user_id = int(value)
            record = self._data.get(user_id)
            name = str(record.get("username")) if record else str(user_id)
            return user_id, name

        key = value.lstrip("@").casefold()
        for user_id, record in self._data.items():
            if str(record.get("username", "")).casefold() == key:
                return user_id, str(record.get("username"))
        return None

    def username(self, user_id: int) -> str | None:
        record = self._data.get(user_id)
        return str(record["username"]) if record else None

    def __len__(self) -> int:
        return len(self._data)

    # --- запись ---------------------------------------------------------- #

    async def save(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # Читаем файл заново и сливаем: второй процесс мог успеть записать
        # других пользователей, пока мы держали свой список в памяти.
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        existing = raw.get("users") if isinstance(raw, dict) else None
        if not isinstance(existing, dict):
            existing = {}

        for user_id, record in self._data.items():
            key = str(user_id)
            old = existing.get(key)
            if isinstance(old, dict) and int(old.get("updated") or 0) > int(
                record.get("updated") or 0
            ):
                continue
            existing[key] = record

        payload = json.dumps({"users": existing}, ensure_ascii=False, indent=2)
        tmp_path = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)
