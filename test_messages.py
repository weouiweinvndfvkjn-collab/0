"""Тесты персональных сообщений для кнопок."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from messages import DEFAULT_USER_ID, MessageStore


class MessageStoreTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "messages.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_each_user_has_own_message(self):
        store = MessageStore(self.path)
        store.set(111, "Привет от первого")
        store.set(222, "Привет от второго")
        self.assertEqual(store.get(111), "Привет от первого")
        self.assertEqual(store.get(222), "Привет от второго")
        self.assertEqual(store.get(333), "")

    def test_legacy_message_is_default(self):
        legacy = self.dir / "message.txt"
        legacy.write_text("Старое общее сообщение", encoding="utf-8")
        store = MessageStore(self.path, legacy_path=legacy)
        self.assertEqual(store.get(111), "Старое общее сообщение")
        self.assertTrue(store.is_default(111))
        self.assertEqual(store.get(DEFAULT_USER_ID), "Старое общее сообщение")

    def test_clear_does_not_fall_back_to_default(self):
        legacy = self.dir / "message.txt"
        legacy.write_text("Старое общее сообщение", encoding="utf-8")
        store = MessageStore(self.path, legacy_path=legacy)
        store.clear(111)
        self.assertEqual(store.get(111), "")
        self.assertFalse(store.is_default(111))
        # Другой пользователь по-прежнему видит общее сообщение.
        self.assertEqual(store.get(222), "Старое общее сообщение")

    async def test_save_and_reload(self):
        store = MessageStore(self.path)
        store.set(111, "Первый")
        store.set(222, "Второй")
        await store.save()

        reloaded = MessageStore(self.path)
        self.assertEqual(reloaded.get(111), "Первый")
        self.assertEqual(reloaded.get(222), "Второй")

    def test_broken_json_ignored(self):
        self.path.write_text("{не json", encoding="utf-8")
        store = MessageStore(self.path)
        self.assertEqual(store.get(111), "")

    def test_legacy_only_used_for_empty_store(self):
        legacy = self.dir / "message.txt"
        legacy.write_text("Старое", encoding="utf-8")
        store = MessageStore(self.path, legacy_path=legacy)
        store.set(111, "Своё")
        self.assertEqual(store.get(111), "Своё")
        # Пользователь без своего текста всё ещё видит старое общее.
        self.assertEqual(store.get(222), "Старое")


if __name__ == "__main__":
    unittest.main()
