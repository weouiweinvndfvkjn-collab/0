"""Тесты справочника username → user_id для /transfer."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from users import UserDirectory


class UserDirectoryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "users.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_find_by_username_is_case_insensitive(self):
        directory = UserDirectory(self.path)
        directory.remember(111, "Vasya", "Вася")
        self.assertEqual(directory.find("@vasya"), (111, "Vasya"))
        self.assertEqual(directory.find("VASYA"), (111, "Vasya"))

    def test_find_by_numeric_id(self):
        directory = UserDirectory(self.path)
        directory.remember(111, "Vasya")
        self.assertEqual(directory.find("111"), (111, "Vasya"))

    def test_unknown_user(self):
        directory = UserDirectory(self.path)
        self.assertIsNone(directory.find("@nobody"))

    def test_username_change_moves_mapping(self):
        directory = UserDirectory(self.path)
        directory.remember(111, "OldName")
        directory.remember(111, "NewName")
        self.assertIsNone(directory.find("@OldName"))
        self.assertEqual(directory.find("@NewName"), (111, "NewName"))

    def test_remember_reports_changes(self):
        directory = UserDirectory(self.path)
        self.assertTrue(directory.remember(111, "Vasya", "Вася"))
        self.assertFalse(directory.remember(111, "Vasya", "Вася"))
        self.assertTrue(directory.remember(111, "Vasya", "Василий"))

    async def test_save_and_reload(self):
        directory = UserDirectory(self.path)
        directory.remember(111, "Vasya", "Вася")
        await directory.save()

        reloaded = UserDirectory(self.path)
        self.assertEqual(reloaded.find("@vasya"), (111, "Vasya"))
        self.assertEqual(len(reloaded), 1)

    async def test_two_instances_do_not_lose_users(self):
        first = UserDirectory(self.path)
        second = UserDirectory(self.path)
        first.remember(111, "First")
        second.remember(222, "Second")
        await first.save()
        await second.save()

        reloaded = UserDirectory(self.path)
        self.assertEqual(reloaded.find("@First"), (111, "First"))
        self.assertEqual(reloaded.find("@Second"), (222, "Second"))

    async def test_find_sees_user_saved_by_another_instance(self):
        # Второй процесс стартовал раньше, чем первый записал пользователя.
        second = UserDirectory(self.path)
        first = UserDirectory(self.path)
        first.remember(333, "Later")
        await first.save()

        self.assertEqual(second.find("@Later"), (333, "Later"))

    def test_user_without_username_not_stored(self):
        directory = UserDirectory(self.path)
        self.assertFalse(directory.remember(111, ""))
        self.assertEqual(len(directory), 0)

    def test_broken_json_ignored(self):
        self.path.write_text("{не json", encoding="utf-8")
        directory = UserDirectory(self.path)
        self.assertEqual(len(directory), 0)

    async def test_saved_file_has_usernames(self):
        directory = UserDirectory(self.path)
        directory.remember(111, "Vasya")
        await directory.save()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["users"]["111"]["username"], "Vasya")


if __name__ == "__main__":
    unittest.main()
