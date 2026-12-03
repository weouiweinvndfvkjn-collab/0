"""Тесты персональных сообщений для кнопок."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from messages import MessageStore, resolve_button_text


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


class MessageCrossProcessTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "messages.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def test_other_process_sees_new_message(self):
        first = MessageStore(self.path)
        second = MessageStore(self.path)
        self.assertEqual(second.get(111), "")

        first.set(111, "Привет")
        await first.save()

        # Второй процесс не перезапускался, но обязан увидеть текст.
        self.assertEqual(second.get(111), "Привет")

    async def test_save_keeps_message_written_by_other_process(self):
        first = MessageStore(self.path)
        second = MessageStore(self.path)
        first.set(111, "Первый")
        await first.save()
        second.set(222, "Второй")
        await second.save()

        third = MessageStore(self.path)
        self.assertEqual(third.get(111), "Первый")
        self.assertEqual(third.get(222), "Второй")

    async def test_saved_mtime_is_not_triggering_constant_reload(self):
        store = MessageStore(self.path)
        store.set(111, "Текст")
        await store.save()
        self.assertEqual(store.get(111), "Текст")
        self.assertEqual(store.get(111), "Текст")


class ResolveButtonTextTest(unittest.TestCase):
    def test_viewer_message_wins_over_transfer_override(self):
        # Иначе после /transfer часть страниц с текстом, часть без.
        text = resolve_button_text("Моё", {"https://t.me/nft/X-1": "Чужое"}, "https://t.me/nft/X-1")
        self.assertEqual(text, "Моё")

    def test_transfer_text_used_when_viewer_has_none(self):
        text = resolve_button_text("", {"https://t.me/nft/X-1": "Чужое"}, "https://t.me/nft/X-1")
        self.assertEqual(text, "Чужое")

    def test_empty_when_nothing_set(self):
        self.assertEqual(resolve_button_text("", {}, "https://t.me/nft/X-1"), "")


if __name__ == "__main__":
    unittest.main()
