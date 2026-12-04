"""Тесты подсчёта NFT-подарков без сети."""

from __future__ import annotations

import unittest

from tg_user import UserScanner

try:
    import telethon  # noqa: F401

    HAS_TELETHON = True
except ImportError:  # pragma: no cover - зависит от окружения
    HAS_TELETHON = False


class FakeClient:
    def __init__(self, counts: list[int]):
        self.counts = counts
        self.calls: list[object] = []

    async def __call__(self, request: object) -> object:
        self.calls.append(request)
        count = self.counts[len(self.calls) - 1]

        class Result:
            pass

        result = Result()
        result.count = count  # type: ignore[attr-defined]
        return result


@unittest.skipUnless(HAS_TELETHON, "telethon не установлен")
class CountNftGiftsTest(unittest.IsolatedAsyncioTestCase):
    async def test_nft_count_is_total_minus_regular(self):
        scanner = UserScanner(1, "hash", "session")
        scanner._client = FakeClient([10, 7])

        nft = await scanner._count_nft_gifts(object())

        self.assertEqual(nft, 3)
        self.assertEqual(len(scanner._client.calls), 2)
        first, second = scanner._client.calls
        self.assertFalse(first.exclude_unique)  # type: ignore[attr-defined]
        self.assertTrue(second.exclude_unique)  # type: ignore[attr-defined]

    async def test_negative_count_is_unknown(self):
        scanner = UserScanner(1, "hash", "session")
        scanner._client = FakeClient([2, 5])

        self.assertIsNone(await scanner._count_nft_gifts(object()))

    async def test_three_or_less_is_not_hidden(self):
        # 3 NFT — ещё разрешено, скрываем только больше трёх.
        scanner = UserScanner(1, "hash", "session")
        scanner._client = FakeClient([8, 5])

        self.assertEqual(await scanner._count_nft_gifts(object()), 3)
