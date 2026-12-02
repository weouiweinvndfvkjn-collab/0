"""Тесты логики /transfer: что остаётся, что уходит получателю."""

from __future__ import annotations

import unittest

from nft_parser import NftItem
from transfer import merge_results, split_results, transfer_texts


def make_items(count: int) -> list[NftItem]:
    return [
        NftItem(
            name="Myth Mask",
            number=str(number),
            link=f"https://t.me/nft/MythMask-{number}",
            owner=f"user{number}",
        )
        for number in range(count)
    ]


class SplitResultsTest(unittest.TestCase):
    def test_first_page_transfers_everything(self):
        kept, remaining = split_results(make_items(25), 0, 10)
        self.assertEqual(kept, [])
        self.assertEqual(len(remaining), 25)

    def test_second_page_keeps_first_page(self):
        kept, remaining = split_results(make_items(25), 1, 10)
        self.assertEqual([item.number for item in kept], [str(n) for n in range(10)])
        self.assertEqual(len(remaining), 15)

    def test_third_page(self):
        kept, remaining = split_results(make_items(25), 2, 10)
        self.assertEqual(len(kept), 20)
        self.assertEqual(len(remaining), 5)

    def test_page_after_end_transfers_nothing(self):
        kept, remaining = split_results(make_items(25), 9, 10)
        self.assertEqual(len(kept), 25)
        self.assertEqual(remaining, [])

    def test_negative_page_treated_as_first(self):
        kept, remaining = split_results(make_items(25), -1, 10)
        self.assertEqual(kept, [])
        self.assertEqual(len(remaining), 25)


class TransferTextsTest(unittest.TestCase):
    def test_sender_default_goes_to_all_transferred(self):
        items = make_items(3)
        texts = transfer_texts(items, {}, "Привет")
        self.assertEqual([texts[item.key] for item in items], ["Привет"] * 3)

    def test_item_override_wins(self):
        items = make_items(2)
        texts = transfer_texts(items, {items[0].key: "Своё"}, "Общее")
        self.assertEqual(texts[items[0].key], "Своё")
        self.assertEqual(texts[items[1].key], "Общее")

    def test_no_message_is_empty_string_not_none(self):
        items = make_items(2)
        texts = transfer_texts(items, {}, None)
        self.assertEqual(texts[items[0].key], "")
        self.assertIsInstance(texts[items[0].key], str)


class MergeResultsTest(unittest.TestCase):
    def test_appends_to_empty(self):
        merged, added, first = merge_results([], make_items(5))
        self.assertEqual(len(merged), 5)
        self.assertEqual(len(added), 5)
        self.assertEqual(first, 0)

    def test_appends_to_existing_and_dedupes(self):
        existing = make_items(3)
        incoming = make_items(5)
        merged, added, first = merge_results(existing, incoming)
        self.assertEqual(len(merged), 5)
        self.assertEqual([item.number for item in added], ["3", "4"])
        self.assertEqual(first, 3)

    def test_nothing_new(self):
        existing = make_items(5)
        merged, added, first = merge_results(existing, make_items(5))
        self.assertEqual(len(merged), 5)
        self.assertEqual(added, [])
        self.assertEqual(first, 5)


if __name__ == "__main__":
    unittest.main()
