"""Тесты ссылок на чат с предзаполненным текстом."""

from __future__ import annotations

import unittest

from links import MAX_MESSAGE_LEN, build_chat_url


class BuildChatUrlTest(unittest.TestCase):
    def test_without_text(self):
        self.assertEqual(build_chat_url("@durov"), "https://t.me/durov")
        self.assertEqual(build_chat_url("durov", "   "), "https://t.me/durov")

    def test_spaces_encoded(self):
        self.assertEqual(
            build_chat_url("durov", "Привет мир"),
            "https://t.me/durov?text=%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82%20%D0%BC%D0%B8%D1%80",
        )

    def test_newlines_encoded(self):
        url = build_chat_url("user", "Первая\nВторая")
        self.assertIn("%0A", url)
        self.assertNotIn("\n", url)

    def test_special_chars_encoded(self):
        url = build_chat_url("user", "? & = #")
        self.assertNotIn("?", url.split("?", 1)[1])
        self.assertIn("%3F", url)
        self.assertIn("%26", url)

    def test_username_strips_at(self):
        self.assertTrue(build_chat_url("@@user", "x").startswith("https://t.me/user?"))

    def test_limit(self):
        self.assertEqual(MAX_MESSAGE_LEN, 500)


if __name__ == "__main__":
    unittest.main()
