"""Тесты выбора новых предметов для повторного «Готово»."""

from __future__ import annotations

import unittest

from nft_parser import NftItem
from pipeline import recover_results, unseen_items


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


class RecoverResultsTest(unittest.TestCase):
    def test_nothing_to_recover_when_results_exist(self):
        items = {item.key: item for item in [make_item(1)]}
        self.assertIsNone(recover_results(items, [make_item(1)], set(), []))
        self.assertIsNone(recover_results({}, [], set(), []))

    def test_auto_added_owners_are_kept(self):
        # Владельцы уже в ЧС, потому что бот сам их туда добавил после «Готово».
        items = {item.key: item for item in [make_item(1), make_item(2)]}
        recovered = recover_results(
            items, [], {"user1", "user2"}, ["user1", "user2"]
        )
        assert recovered is not None
        kept, stats = recovered
        self.assertEqual([item.number for item in kept], ["1", "2"])
        self.assertEqual(stats.blacklisted, 0)

    def test_manual_blacklist_still_hidden(self):
        items = {item.key: item for item in [make_item(1), make_item(2)]}
        recovered = recover_results(items, [], {"user1", "user2"}, ["user2"])
        assert recovered is not None
        kept, stats = recovered
        self.assertEqual([item.number for item in kept], ["2"])
        self.assertEqual(stats.blacklisted, 1)

    def test_all_hidden_gives_none(self):
        items = {item.key: item for item in [make_item(1)]}
        self.assertIsNone(recover_results(items, [], {"user1"}, []))

    def test_owner_duplicates_collapse(self):
        first = make_item(1)
        second = NftItem(
            name="Myth Mask",
            number="2",
            link="https://t.me/nft/MythMask-2",
            owner="user1",
        )
        items = {item.key: item for item in [first, second]}
        recovered = recover_results(items, [], set(), [])
        assert recovered is not None
        kept, stats = recovered
        self.assertEqual(len(kept), 1)
        self.assertEqual(stats.duplicate_owners, 1)


if __name__ == "__main__":
    unittest.main()
