"""Тесты сохранения сессий: выдача должна переживать перезапуск."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nft_parser import FilterStats, NftItem
from sessions import SessionStore, UserSession, stored_is_newer


def make_item(number: str, owner: str | None = "user") -> NftItem:
    return NftItem(
        name="Myth Mask",
        number=number,
        link=f"https://t.me/nft/MythMask-{number}",
        owner=owner,
    )


class SessionStoreTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sessions.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def test_missing_user_returns_none(self):
        store = SessionStore(self.path)
        self.assertIsNone(await store.load(111))

    async def test_roundtrip_keeps_results_and_page(self):
        store = SessionStore(self.path)
        session = UserSession(
            user_id=111,
            pages=2,
            duplicates=3,
            page=1,
            new_added=4,
            push_failed=True,
            enrich_checked=5,
            enrich_hidden=2,
            results_chat_id=555,
            results_message_id=777,
        )
        session.items = {item.key: item for item in [make_item("1"), make_item("2")]}
        session.results = [make_item("3"), make_item("4")]
        session.stats = FilterStats(
            total=10,
            unique=8,
            duplicates=2,
            burned=1,
            no_owner=1,
            blacklisted=3,
            duplicate_owners=1,
        )
        await store.save(session)

        reloaded = SessionStore(self.path)
        loaded = await reloaded.load(111)
        assert loaded is not None
        self.assertEqual(loaded.user_id, 111)
        self.assertEqual(loaded.pages, 2)
        self.assertEqual(loaded.duplicates, 3)
        self.assertEqual(loaded.page, 1)
        self.assertEqual(loaded.new_added, 4)
        self.assertTrue(loaded.push_failed)
        self.assertEqual(loaded.enrich_checked, 5)
        self.assertEqual(loaded.enrich_hidden, 2)
        self.assertEqual(loaded.results_chat_id, 555)
        self.assertEqual(loaded.results_message_id, 777)
        self.assertEqual([i.number for i in loaded.results], ["3", "4"])
        self.assertEqual(set(loaded.items), {make_item("1").key, make_item("2").key})
        assert loaded.stats is not None
        self.assertEqual(loaded.stats.blacklisted, 3)
        self.assertEqual(loaded.stats.kept, 2)

    async def test_users_are_independent(self):
        store = SessionStore(self.path)
        first = UserSession(user_id=1, results=[make_item("1")])
        second = UserSession(user_id=2, results=[make_item("2")])
        await store.save(first)
        await store.save(second)

        loaded_first = await store.load(1)
        loaded_second = await store.load(2)
        assert loaded_first is not None and loaded_second is not None
        self.assertEqual(len(loaded_first.results), 1)
        self.assertEqual(loaded_second.results[0].number, "2")

    async def test_delete(self):
        store = SessionStore(self.path)
        await store.save(UserSession(user_id=1, results=[make_item("1")]))
        await store.delete(1)
        self.assertIsNone(await store.load(1))

    async def test_broken_json_ignored(self):
        self.path.write_text("{это не json", encoding="utf-8")
        store = SessionStore(self.path)
        self.assertIsNone(await store.load(1))
        await store.save(UserSession(user_id=1, results=[make_item("1")]))
        self.assertIsNotNone(await store.load(1))

    async def test_item_without_link_skipped(self):
        self.path.write_text(
            '{"users": {"1": {"results": [{"name": "X", "number": "1"}]}}}',
            encoding="utf-8",
        )
        loaded = await SessionStore(self.path).load(1)
        assert loaded is not None
        self.assertEqual(loaded.results, [])

    async def test_added_owners_and_timestamp_roundtrip(self):
        store = SessionStore(self.path)
        session = UserSession(
            user_id=1,
            results=[make_item("1")],
            added_owners={"vasya", "petya"},
            updated_at=1234.5,
        )
        await store.save(session)

        loaded = await SessionStore(self.path).load(1)
        assert loaded is not None
        self.assertEqual(loaded.added_owners, {"vasya", "petya"})
        self.assertEqual(loaded.updated_at, 1234.5)

    async def test_old_record_without_timestamp_loads(self):
        self.path.write_text(
            '{"users": {"1": {"results": [], "items": {}}}}', encoding="utf-8"
        )
        loaded = await SessionStore(self.path).load(1)
        assert loaded is not None
        self.assertEqual(loaded.updated_at, 0.0)
        self.assertEqual(loaded.added_owners, set())


class StoredIsNewerTest(unittest.TestCase):
    def test_newer_disk_copy_wins(self):
        self.assertTrue(
            stored_is_newer(UserSession(updated_at=2.0), UserSession(updated_at=1.0))
        )

    def test_older_disk_copy_does_not_clobber_memory(self):
        # Запись на диск не удалась: в памяти штамп свежее.
        self.assertFalse(
            stored_is_newer(UserSession(updated_at=1.0), UserSession(updated_at=2.0))
        )

    def test_equal_up_to_date(self):
        self.assertFalse(
            stored_is_newer(UserSession(updated_at=3.0), UserSession(updated_at=3.0))
        )


if __name__ == "__main__":
    unittest.main()
