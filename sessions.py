"""Сохранение сессий поиска на диск.

Раньше сессии жили только в памяти: после перезапуска бота кнопки ◀️ ▶️
отвечали «Список устарел». Теперь выдача и накопленные страницы лежат в
`data/sessions.json`, поэтому переживают рестарт, а при нескольких процессах
с общим диском подхватывают актуальную страницу друг у друга.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from nft_parser import FilterStats, NftItem

SCHEMA_VERSION = 1


@dataclass
class UserSession:
    """Накопленные страницы одного пользователя."""

    user_id: int = 0
    items: dict[str, NftItem] = field(default_factory=dict)
    pages: int = 0
    duplicates: int = 0
    results: list[NftItem] = field(default_factory=list)
    stats: FilterStats | None = None
    page: int = 0
    new_added: int = 0
    push_failed: bool = False
    # Текст сообщения для конкретных NFT. Нужен после /transfer: получатель
    # должен открывать чат с текстом отправителя, а не своим.
    message_overrides: dict[str, str] = field(default_factory=dict)
    # Владельцы, которых бот сам добавил в ЧС после «Готово». Нужны, чтобы
    # восстановить потерянную выдачу: при повторной фильтрации эти ники уже
    # лежат в ЧС и без исключения выкинули бы весь список.
    added_owners: set[str] = field(default_factory=set)
    # Сколько владельцев проверено через user-сессию и сколько скрыто после
    # проверки по NFT-подаркам/рейтингу.
    enrich_checked: int = 0
    enrich_hidden: int = 0
    # Время последнего сохранения. Защищает от того, чтобы устаревшая копия
    # с диска затёрла более свежую сессию в памяти (например, если запись
    # на диск не удалась из-за переполнения).
    updated_at: float = 0.0
    # Куда отредактировать выдачу после /transfer. Живёт только в памяти,
    # но id сообщения сохраняем — он нужен после перезапуска.
    results_chat_id: int | None = None
    results_message_id: int | None = None
    # Не сохраняются на диск:
    status_message: Any = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def stored_is_newer(stored: UserSession, current: UserSession) -> bool:
    """Стоит ли заменить сессию в памяти копией с диска.

    Если запись на диск сорвалась, в памяти остаётся более свежий `updated_at`,
    и старая копия не должна затирать актуальную выдачу.
    """
    return float(stored.updated_at) > float(current.updated_at)


def _item_to_dict(item: NftItem) -> dict[str, Any]:
    return asdict(item)
def _item_from_dict(raw: object) -> NftItem | None:
    if not isinstance(raw, dict):
        return None
    if not raw.get("link"):
        return None
    return NftItem(
        name=str(raw.get("name", "")),
        number=str(raw.get("number", "")),
        link=str(raw.get("link", "")),
        owner=(str(raw["owner"]) if raw.get("owner") else None),
        burned=bool(raw.get("burned", False)),
    )


def _stats_from_dict(raw: object) -> FilterStats | None:
    if not isinstance(raw, dict):
        return None
    return FilterStats(
        **{
            name: int(raw.get(name, 0) or 0)
            for name in FilterStats.__dataclass_fields__
        }
    )


def _session_to_record(session: UserSession) -> dict[str, Any]:
    return {
        "items": {key: _item_to_dict(item) for key, item in session.items.items()},
        "pages": int(session.pages),
        "duplicates": int(session.duplicates),
        "results": [_item_to_dict(item) for item in session.results],
        "stats": asdict(session.stats) if session.stats is not None else None,
        "page": int(session.page),
        "new_added": int(session.new_added),
        "push_failed": bool(session.push_failed),
        "message_overrides": {
            str(key): str(value) for key, value in session.message_overrides.items()
        },
        "added_owners": sorted(session.added_owners),
        "enrich_checked": int(session.enrich_checked),
        "enrich_hidden": int(session.enrich_hidden),
        "updated_at": float(session.updated_at),
        "results_chat_id": session.results_chat_id,
        "results_message_id": session.results_message_id,
    }


def _session_from_record(user_id: int, record: dict[str, Any]) -> UserSession:
    items: dict[str, NftItem] = {}
    raw_items = record.get("items")
    if isinstance(raw_items, dict):
        for key, value in raw_items.items():
            item = _item_from_dict(value)
            if item is not None:
                items[str(key)] = item

    results: list[NftItem] = []
    raw_results = record.get("results")
    if isinstance(raw_results, list):
        for value in raw_results:
            item = _item_from_dict(value)
            if item is not None:
                results.append(item)

    chat_id = record.get("results_chat_id")
    message_id = record.get("results_message_id")

    overrides: dict[str, str] = {}
    raw_overrides = record.get("message_overrides")
    if isinstance(raw_overrides, dict):
        for key, value in raw_overrides.items():
            if isinstance(value, str):
                overrides[str(key)] = value

    added_owners: set[str] = set()
    raw_owners = record.get("added_owners")
    if isinstance(raw_owners, list):
        added_owners = {str(name).casefold() for name in raw_owners if name}

    return UserSession(
        user_id=user_id,
        items=items,
        pages=int(record.get("pages", 0) or 0),
        duplicates=int(record.get("duplicates", 0) or 0),
        results=results,
        stats=_stats_from_dict(record.get("stats")),
        page=int(record.get("page", 0) or 0),
        new_added=int(record.get("new_added", 0) or 0),
        push_failed=bool(record.get("push_failed", False)),
        message_overrides=overrides,
        added_owners=added_owners,
        enrich_checked=int(record.get("enrich_checked", 0) or 0),
        enrich_hidden=int(record.get("enrich_hidden", 0) or 0),
        updated_at=float(record.get("updated_at", 0.0) or 0.0),
        results_chat_id=int(chat_id) if isinstance(chat_id, int) else None,
        results_message_id=int(message_id) if isinstance(message_id, int) else None,
    )


class SessionStore:
    """Хранит одну запись на пользователя в общем JSON-файле."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._write_lock = asyncio.Lock()

    # --- чтение ---------------------------------------------------------- #

    def _read_document(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        if not isinstance(raw.get("users"), dict):
            raw["users"] = {}
        raw["version"] = SCHEMA_VERSION
        return raw

    async def load(self, user_id: int) -> UserSession | None:
        record = await asyncio.to_thread(self._load_record, user_id)
        if record is None:
            return None
        return _session_from_record(user_id, record)

    def _load_record(self, user_id: int) -> dict[str, Any] | None:
        record = self._read_document()["users"].get(str(user_id))
        return record if isinstance(record, dict) else None

    # --- запись ---------------------------------------------------------- #

    async def save(self, session: UserSession) -> None:
        async with self._write_lock:
            await asyncio.to_thread(self._save_record, session)

    def _save_record(self, session: UserSession) -> None:
        document = self._read_document()
        document["users"][str(session.user_id)] = _session_to_record(session)
        self._write_document(document)

    async def delete(self, user_id: int) -> None:
        async with self._write_lock:
            await asyncio.to_thread(self._delete_record, user_id)

    def _delete_record(self, user_id: int) -> None:
        document = self._read_document()
        if document["users"].pop(str(user_id), None) is not None:
            self._write_document(document)

    def _write_document(self, document: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(document, ensure_ascii=False, indent=2)
        # У каждого процесса свой tmp: два бота не затрут файл друг друга.
        tmp_path = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)
