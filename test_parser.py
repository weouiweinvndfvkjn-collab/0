"""Тесты парсера и фильтра. Запуск: python -m unittest test_parser -v"""

from __future__ import annotations

import unittest

from blacklist import normalize_username
from nft_parser import collect_owners, filter_items, parse_items

SAMPLE_PAGE = """Результаты поиска по установленному фильтру (19657)
Модели: Bitcoinicle, Fatality, Golden Ram + 131 (Myth Mask)
Фоны: Khaki Green, Ranger Green, Hunter Green + 15

• Myth Mask #77014 (https://t.me/nft/MythMask-77014) (burned)

• Myth Mask #77004 (https://t.me/nft/MythMask-77004) (burned)

• Myth Mask #77003 (https://t.me/nft/MythMask-77003) (burned)

• Myth Mask #77003 (https://t.me/nft/MythMask-77003)
  Модель: 🎨Panther
  Фон: 🎨Fandango
  Узор: Human Scull
  Владелец: @o10292892

• Myth Mask #77000 (https://t.me/nft/MythMask-77000)
  Модель: 🎨Soft Bloom
  Фон: 🎨Sapphire
  Узор: Thief
  Владелец: @truebiessed

• Myth Mask #76995 (https://t.me/nft/MythMask-76995) (burned)

• Myth Mask #76993 (https://t.me/nft/MythMask-76993) (burned)

• Myth Mask #76993 (https://t.me/nft/MythMask-76993)
  Модель: 🎨Midas Bear
  Фон: 🎨Satin Gold
  Узор: Unicorn Head
  Владелец: @usluga

• Myth Mask #76987 (https://t.me/nft/MythMask-76987)
  Модель: 🎨Medusa
  Фон: 🎨Pine Green
  Узор: Crystal
  Владелец: @nxxrtq

• Myth Mask #76986 (https://t.me/nft/MythMask-76986)
  Модель: 🎨Wild Stallion
  Фон: 🎨Fandango
  Узор: Serpent
  Владелец: @artur_blockchain

• Myth Mask #76985 (https://t.me/nft/MythMask-76985) (burned)

• Myth Mask #76981 (https://t.me/nft/MythMask-76981)
  Модель: 🎨Sacred Glass
  Фон: 🎨Silver Blue
  Узор: Dice

• Myth Mask #76972 (https://t.me/nft/MythMask-76972)
  Модель: 🎨Kaleidoscope
  Фон: 🎨Sapphire
  Узор: Scarab

• Myth Mask #76964 (https://t.me/nft/MythMask-76964)
  Модель: 🎨Nerdy
  Фон: 🎨Mustard
  Узор: Toy Bucket

• Myth Mask #76960 (https://t.me/nft/MythMask-76960)
  Модель: 🎨Hannibal
  Фон: 🎨Mustard
  Узор: Horseshoe
  Владелец: @s3swq

• Myth Mask #76956 (https://t.me/nft/MythMask-76956)
  Модель: 🎨Giggle Grief
  Фон: 🎨Hunter Green
  Узор: Gravestone
  Владелец: @gefis12

• Myth Mask #76950 (https://t.me/nft/MythMask-76950)
  Модель: 🎨Lucky Rabbit
  Фон: 🎨Pure Gold
  Узор: Light Bulb
  Владелец: @lesiie_burke

• Myth Mask #76949 (https://t.me/nft/MythMask-76949) (burned)

• Myth Mask #76946 (https://t.me/nft/MythMask-76946)
  Модель: 🎨Third Eye
  Фон: 🎨Coral Red
  Узор: Eggplant
  Владелец: @vvtope4

• Myth Mask #76939 (https://t.me/nft/MythMask-76939) (burned)
"""


class FakeBlacklist:
    def __init__(self, names=()):
        self.names = {name.casefold() for name in names}

    def __contains__(self, value):
        return (value or "").casefold() in self.names


class ParserTest(unittest.TestCase):
    def test_parses_all_items(self):
        items = parse_items(SAMPLE_PAGE)
        self.assertEqual(len(items), 20)
        self.assertEqual(items[0].name, "Myth Mask")
        self.assertEqual(items[0].number, "77014")
        self.assertTrue(items[0].burned)
        self.assertIsNone(items[0].owner)

    def test_owner_and_burned_fields(self):
        items = parse_items(SAMPLE_PAGE)
        by_number = {}
        for item in items:
            by_number.setdefault(item.number, []).append(item)

        self.assertEqual(by_number["77000"][0].owner, "truebiessed")
        self.assertFalse(by_number["77000"][0].burned)
        self.assertEqual(by_number["76946"][0].owner, "vvtope4")
        self.assertIsNone(by_number["76981"][0].owner)

    def test_dedupe_and_filter(self):
        items = parse_items(SAMPLE_PAGE)
        kept, stats = filter_items(items, FakeBlacklist({"usluga", "truebiessed"}))
        self.assertEqual(stats.total, 20)
        self.assertEqual(stats.unique, 18)
        self.assertEqual(stats.duplicates, 2)
        self.assertEqual(stats.burned, 6)
        self.assertEqual(stats.no_owner, 3)
        self.assertEqual(stats.blacklisted, 2)
        self.assertEqual(len(kept), 7)
        self.assertEqual(
            kept[-1].display,
            "• Myth Mask #76946 (https://t.me/nft/MythMask-76946) @vvtope4",
        )

    def test_case_insensitive_blacklist(self):
        items = parse_items(SAMPLE_PAGE)
        kept, stats = filter_items(items, FakeBlacklist({"VvToPe4"}))
        self.assertEqual(stats.blacklisted, 1)
        self.assertNotIn("76946", {item.number for item in kept})

    def test_one_line_per_owner(self):
        text = (
            "• Myth Mask #1 (https://t.me/nft/MythMask-1)\n"
            "  Владелец: @same_user\n"
            "• Myth Mask #2 (https://t.me/nft/MythMask-2)\n"
            "  Владелец: @SAME_USER\n"
            "• Myth Mask #3 (https://t.me/nft/MythMask-3)\n"
            "  Владелец: @other_user\n"
        )
        kept, stats = filter_items(parse_items(text), FakeBlacklist())
        self.assertEqual([item.owner for item in kept], ["same_user", "other_user"])
        self.assertEqual(stats.duplicate_owners, 1)

    def test_collect_owners_unique(self):
        text = (
            "• Myth Mask #1 (https://t.me/nft/MythMask-1)\n"
            "  Владелец: @same_user\n"
            "• Myth Mask #2 (https://t.me/nft/MythMask-2)\n"
            "  Владелец: @SAME_USER\n"
            "• Myth Mask #3 (https://t.me/nft/MythMask-3)\n"
            "  Владелец: @other_user\n"
        )
        self.assertEqual(
            collect_owners(parse_items(text)), ["same_user", "other_user"]
        )

    def test_two_pages_in_one_text(self):
        text = SAMPLE_PAGE + "\n" + SAMPLE_PAGE.replace("76939", "76000")
        items = parse_items(text)
        self.assertEqual(len(items), 40)

    def test_owner_link_form(self):
        text = (
            "• Myth Mask #1 (https://t.me/nft/MythMask-1)\n"
            "  Владелец: https://t.me/some_user\n"
        )
        items = parse_items(text)
        self.assertEqual(items[0].owner, "some_user")

    def test_plain_name_is_not_owner(self):
        text = (
            "• Myth Mask #2 (https://t.me/nft/MythMask-2)\n"
            "  Владелец: Иван Иванов\n"
        )
        self.assertIsNone(parse_items(text)[0].owner)

    def test_builds_link_when_missing(self):
        text = (
            "Результаты поиска по установленному фильтру (19657)\n"
            "• Myth Mask #159665\n"
            "  Модель: 🎨Panther\n"
            "  Владелец: @someone\n"
            "• Golden Ram #42 (burned)\n"
        )
        items = parse_items(text)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].link, "https://t.me/nft/MythMask-159665")
        self.assertEqual(items[0].owner, "someone")
        self.assertEqual(
            items[0].display,
            "• Myth Mask #159665 (https://t.me/nft/MythMask-159665) @someone",
        )
        self.assertEqual(items[1].link, "https://t.me/nft/GoldenRam-42")
        self.assertTrue(items[1].burned)

    def test_builds_link_without_bullet_on_page(self):
        text = (
            "Результаты поиска (10)\n"
            "Myth Mask #159665\n"
            "Владелец: @someone\n"
        )
        items = parse_items(text)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].owner, "someone")

    def test_random_text_is_not_parsed(self):
        self.assertEqual(parse_items("Скидка #123 на всё"), [])
        self.assertEqual(parse_items("просто текст #456"), [])
        self.assertEqual(parse_items("смотри • Item #789"), [])
        self.assertEqual(parse_items("продам Myth Mask #159665 дёшево"), [])

    def test_bare_item_line(self):
        items = parse_items("Myth Mask #159665")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].link, "https://t.me/nft/MythMask-159665")
        self.assertEqual(
            items[0].display,
            "• Myth Mask #159665 (https://t.me/nft/MythMask-159665)",
        )

    def test_apostrophe_name_link(self):
        items = parse_items("• Durov's Cap #7\n  Владелец: @durov\n")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].link, "https://t.me/nft/DurovsCap-7")
        self.assertEqual(items[0].owner, "durov")

    def test_emoji_and_number_sign(self):
        items = parse_items("🎁 Myth Mask №159665\n🎁 Golden Ram #42")
        self.assertEqual([item.link for item in items], [
            "https://t.me/nft/MythMask-159665",
            "https://t.me/nft/GoldenRam-42",
        ])
        self.assertEqual([item.name for item in items], ["Myth Mask", "Golden Ram"])

    def test_nbsp_and_zero_width(self):
        items = parse_items("Myth\u00a0Mask\u200b #159665")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].link, "https://t.me/nft/MythMask-159665")

    def test_fallback_with_inner_emoji(self):
        items = parse_items("Myth 🎁 Mask #159665")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].link, "https://t.me/nft/MythMask-159665")


class BlacklistNameTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_username("@User"), "User")
        self.assertEqual(normalize_username("https://t.me/User"), "User")
        self.assertEqual(normalize_username("t.me/User"), "User")
        self.assertEqual(normalize_username("VvToPe4"), "VvToPe4")
        self.assertIsNone(normalize_username("https://t.me/nft/MythMask-1"))
        self.assertIsNone(normalize_username("Иван Иванов"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
