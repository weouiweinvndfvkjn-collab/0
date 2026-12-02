"""Тесты выбора новых предметов для повторного «Готово»."""

from __future__ import annotations

import unittest

from nft_parser import NftItem
from pipeline import unseen_items


def make_item(number: int) -> NftItem:
    return NftItem(
        name="Myth Mask",
        number=str(number),
        link=f"https://t.me/nft/MythMask-{number}",
        owner=f"user{number}",
    )


class UnseenItemsTest(unittest.TestCase):
    def test_all_items_are_new_for_empty_results(self):
        items = {item.key: item for item in [make_item(1), make_item(2)]}
        self.assertEqual(
            [item.number for item in unseen_items(items, [])], ["1", "2"]
        )

    def test_already_shown_items_are_skipped(self):
        first = make_item(1)
        items = {item.key: item for item in [first, make_item(2)]}
        self.assertEqual(
            [item.number for item in unseen_items(items, [first])], ["2"]
        )

    def test_repeated_done_has_nothing_new(self):
        shown = [make_item(1), make_item(2)]
        items = {item.key: item for item in shown}
        self.assertEqual(unseen_items(items, shown), [])

    def test_order_is_preserved(self):
        items = {item.key: item for item in [make_item(3), make_item(1)]}
        self.assertEqual(
            [item.number for item in unseen_items(items, [])], ["3", "1"]
        )


if __name__ == "__main__":
    unittest.main()
