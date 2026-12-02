"""Сообщения для кнопок-ссылок: у каждого пользователя своё."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

# Ключ для старого общего сообщения из data/message.txt.
DEFAULT_USER_ID = 0


class MessageStore:
    """Хранит текст сообщения отдельно для каждого Telegram-пользователя."""

    def __init__(self, path: Path, legacy_path: Path | None = None) -> None:
        self.path = path
        self.legacy_path = legacy_path
        self._data: dict[int, str] = {}
        self._lock = asyncio.Lock()
        self.load()

    def load(self) -> int:
        data: dict[int, str] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                try:
                    user_id = int(key)
                except (TypeError, ValueError):
                    continue
                if isinstance(value, str):
                    data[user_id] = value.strip()

        # Первый запуск новой версии: старое общее сообщение становится
        # текстом по умолчанию, пока пользователь не задаст своё.
        if not data and self.legacy_path is not None:
            try:
                legacy = self.legacy_path.read_text(encoding="utf-8").strip()
            except OSError:
                legacy = ""
            if legacy:
                data[DEFAULT_USER_ID] = legacy

        self._data = data
        return len(data)

    def get(self, user_id: int) -> str:
        """Своё сообщение пользователя или общее по умолчанию."""
        if user_id in self._data:
            return self._data[user_id]
        return self._data.get(DEFAULT_USER_ID, "")

    def is_default(self, user_id: int) -> bool:
        """True, если показано общее сообщение, а не личное."""
        return user_id not in self._data and DEFAULT_USER_ID in self._data

    def set(self, user_id: int, text: str) -> None:
        self._data[user_id] = (text or "").strip()

    def clear(self, user_id: int) -> None:
        # Пустая строка важна: она означает «своё сообщение очищено»,
        # а не «возвращаемся к общему».
        self._data[user_id] = ""

    async def save(self) -> None:
        async with self._lock:
            payload = json.dumps(
                {str(key): value for key, value in self._data.items()},
                ensure_ascii=False,
                indent=2,
            )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_name(self.path.name + ".tmp")
            await asyncio.to_thread(tmp_path.write_text, payload, encoding="utf-8")
            await asyncio.to_thread(os.replace, tmp_path, self.path)
