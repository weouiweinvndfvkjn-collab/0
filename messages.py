"""Сообщения для кнопок-ссылок: у каждого пользователя своё."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Mapping

# Старый общий ключ из data/message.txt — больше не используется.
_LEGACY_USER_ID = 0


def resolve_button_text(
    viewer_message: str, overrides: Mapping[str, str], item_key: str
) -> str:
    """Что подставить в кнопку владельца.

    Текущее `/msg` того, кто смотрит список, важнее всего: так текст
    одинаковый на всех страницах. Текст отправителя из `/transfer`
    используется только если у смотрящего своего сообщения нет.
    """
    if viewer_message:
        return viewer_message
    return str(overrides.get(item_key) or "")


class MessageStore:
    """Хранит текст сообщения отдельно для каждого Telegram-пользователя."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[int, str] = {}
        self._dirty: set[int] = set()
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
    def _parse(raw: object) -> dict[int, str]:
        data: dict[int, str] = {}
        if not isinstance(raw, dict):
            return data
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
        """Подхватывает `/msg`, сохранённый другим процессом бота."""
        if self._dirty:
            # Свои несохранённые правки не затираем.
            return
        if self._disk_mtime() != self._mtime:
            self.load()

    def get(self, user_id: int) -> str:
        """Только сообщение этого пользователя. Чужого здесь нет."""
        self._maybe_reload()
        return self._data.get(user_id, "")

    def set(self, user_id: int, text: str) -> None:
        self._data[user_id] = (text or "").strip()
        self._dirty.add(user_id)

    def clear(self, user_id: int) -> None:
        self._data[user_id] = ""
        self._dirty.add(user_id)

    def __len__(self) -> int:
        return len(self._data)

    # --- запись ---------------------------------------------------------- #

    async def save(self) -> None:
        async with self._lock:
            changed = {uid: self._data.get(uid, "") for uid in self._dirty}
            await asyncio.to_thread(self._save, changed)
            self._dirty.difference_update(changed)

    def _save(self, changed: dict[int, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # Читаем файл заново и меняем только свои записи: второй процесс
        # мог сохранить /msg других пользователей, пока мы держали копию.
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        document = {str(uid): text for uid, text in self._parse(raw).items()}
        for user_id, text in changed.items():
            if user_id == _LEGACY_USER_ID:
                continue
            document[str(user_id)] = (text or "").strip()

        payload = json.dumps(document, ensure_ascii=False, indent=2)
        tmp_path = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)
        self._mtime = self._disk_mtime()
