"""Тесты нарезки выдачи на страницы."""

from __future__ import annotations

import unittest

from paging import next_page, page_slice


class PageSliceTest(unittest.TestCase):
    def test_empty_list_still_has_one_page(self):
        chunk, page, pages = page_slice([], 5, 10)
        self.assertEqual(chunk, [])
        self.assertEqual(page, 0)
        self.assertEqual(pages, 1)

    def test_first_page(self):
        items = list(range(25))
        chunk, page, pages = page_slice(items, 0, 10)
        self.assertEqual(chunk, list(range(10)))
        self.assertEqual((page, pages), (0, 3))

    def test_last_partial_page(self):
        items = list(range(25))
        chunk, page, pages = page_slice(items, 2, 10)
        self.assertEqual(chunk, [20, 21, 22, 23, 24])
        self.assertEqual((page, pages), (2, 3))

    def test_page_above_range_is_clamped(self):
        items = list(range(25))
        chunk, page, pages = page_slice(items, 99, 10)
        self.assertEqual(chunk, [20, 21, 22, 23, 24])
        self.assertEqual((page, pages), (2, 3))

    def test_negative_page_is_clamped(self):
        items = list(range(25))
        chunk, page, pages = page_slice(items, -4, 10)
        self.assertEqual(chunk, list(range(10)))
        self.assertEqual((page, pages), (0, 3))

    def test_invalid_per_page(self):
        with self.assertRaises(ValueError):
            page_slice([1], 0, 0)


class NextPageTest(unittest.TestCase):
    def test_next(self):
        self.assertEqual(next_page(0, 1, 3), 1)

    def test_prev(self):
        self.assertEqual(next_page(1, -1, 3), 0)

    def test_does_not_go_below_zero(self):
        self.assertEqual(next_page(0, -1, 3), 0)

    def test_does_not_go_past_last(self):
        self.assertEqual(next_page(2, 1, 3), 2)


if __name__ == "__main__":
    unittest.main()
