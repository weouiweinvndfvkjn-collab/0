"""Тесты персональных сообщений для кнопок."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from messages import MessageStore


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

    def test_clear_does_not_restore_anything(self):
        store = MessageStore(self.path)
        store.set(111, "Своё")
        store.clear(111)
        self.assertEqual(store.get(111), "")
        # Другой пользователь как был пустым, так и остался.
        self.assertEqual(store.get(222), "")

    def test_old_global_message_is_ignored(self):
        # Так выглядел старый общий текст: ключ "0".
        self.path.write_text(
            json.dumps({"0": "Чужое общее", "111": "Своё"}),
            encoding="utf-8",
        )
        store = MessageStore(self.path)
        self.assertEqual(store.get(111), "Своё")
        self.assertEqual(store.get(222), "")

    async def test_old_global_message_removed_after_save(self):
        self.path.write_text(json.dumps({"0": "Чужое общее"}), encoding="utf-8")
        store = MessageStore(self.path)
        store.set(111, "Своё")
        await store.save()

        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("0", saved)
        self.assertEqual(saved["111"], "Своё")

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


if __name__ == "__main__":
    unittest.main()
