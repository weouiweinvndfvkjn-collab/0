"""Сообщения для кнопок-ссылок: у каждого пользователя своё."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

# Старый общий ключ из data/message.txt — больше не используется.
_LEGACY_USER_ID = 0


class MessageStore:
    """Хранит текст сообщения отдельно для каждого Telegram-пользователя."""

    def __init__(self, path: Path) -> None:
        self.path = path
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
                if user_id == _LEGACY_USER_ID:
                    # Раньше здесь лежало общее сообщение — его видели все.
                    # Теперь не показываем его никому.
                    continue
                if isinstance(value, str):
                    data[user_id] = value.strip()

        self._data = data
        return len(data)

    def get(self, user_id: int) -> str:
        """Только сообщение этого пользователя. Чужого здесь нет."""
        return self._data.get(user_id, "")

    def set(self, user_id: int, text: str) -> None:
        self._data[user_id] = (text or "").strip()

    def clear(self, user_id: int) -> None:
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
