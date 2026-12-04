"""Тесты проверки профилей без сети."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from enrich import Enricher, filter_results
from nft_parser import NftItem
from profiles import Profile, ProfileStore


class FakeScanner:
    ready = True

    def __init__(self, profiles: dict[str, Profile], fail: set[str] | None = None):
        self.profiles = profiles
        self.fail = fail or set()
        self.calls: list[str] = []

    async def fetch(self, username: str) -> Profile:
        self.calls.append(username)
        if username in self.fail:
            raise ValueError("профиль закрыт")
        return self.profiles[username]

    async def close(self) -> None:
        pass


def item(owner: str, number: str = "1") -> NftItem:
    return NftItem(
        name="Myth Mask",
        number=number,
        link=f"https://t.me/nft/MythMask-{number}",
        owner=owner,
    )


class EnricherTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "profiles.json"
        self.store = ProfileStore(self.path)
        self.slept: list[float] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def scanner(self, profiles: dict[str, Profile], fail=None) -> FakeScanner:
        return FakeScanner(profiles, fail)

    async def test_cache_prevents_repeated_requests(self):
        scanner = self.scanner(
            {
                "a": Profile(username="a", nft_gifts=1, checked_at=time.time()),
                "b": Profile(username="b", nft_gifts=2, checked_at=time.time()),
            }
        )
        enricher = Enricher(scanner, self.store, delay=0, sleep=self._sleep)

        first = await enricher.fetch_many(["a", "b"])
        second = await enricher.fetch_many(["a", "b"])

        self.assertEqual(scanner.calls, ["a", "b"])
        self.assertEqual(first["a"].nft_gifts, 1)
        self.assertEqual(second["b"].nft_gifts, 2)
        self.assertEqual(self.slept, [0])

    async def test_progress_reports_every_owner(self):
        scanner = self.scanner(
            {
                "a": Profile(username="a", nft_gifts=1, checked_at=time.time()),
                "b": Profile(username="b", nft_gifts=2, checked_at=time.time()),
            }
        )
        enricher = Enricher(scanner, self.store, delay=0, sleep=self._sleep)
        seen: list[tuple[int, int, str]] = []

        async def progress(done: int, total: int, username: str) -> None:
            seen.append((done, total, username))

        await enricher.fetch_many(["a", "b"], progress)
        self.assertEqual(seen, [(1, 2, "a"), (2, 2, "b")])

    async def test_error_profile_is_cached_and_not_hidden(self):
        scanner = self.scanner({}, fail={"a"})
        enricher = Enricher(
            scanner,
            self.store,
            delay=0,
            error_ttl_seconds=600,
            sleep=self._sleep,
            clock=lambda: 100.0,
        )

        result = await enricher.fetch_many(["a"])
        self.assertTrue(result["a"].error)
        self.assertEqual(scanner.calls, ["a"])

        # Повторно не дёргаем: ошибка закэширована на error_ttl_seconds.
        await enricher.fetch_many(["a"])
        self.assertEqual(scanner.calls, ["a"])

    async def test_partial_failure_keeps_previous_data(self):
        self.store.set(
            Profile(username="a", nft_gifts=5, level=3, checked_at=0.0)
        )
        scanner = self.scanner(
            {
                "a": Profile(
                    username="a",
                    nft_gifts=None,
                    level=None,
                    checked_at=time.time(),
                )
            }
        )
        enricher = Enricher(scanner, self.store, delay=0, sleep=self._sleep)

        result = await enricher.fetch_many(["a"])
        self.assertEqual(result["a"].nft_gifts, 5)
        self.assertEqual(result["a"].level, 3)

    async def test_flood_wait_stops_the_run(self):
        class FloodWaitError(Exception):
            seconds = 30

        class FloodScanner(FakeScanner):
            async def fetch(self, username: str) -> Profile:
                self.calls.append(username)
                raise FloodWaitError("wait 30 seconds")

        scanner = FloodScanner({})
        enricher = Enricher(scanner, self.store, delay=0, sleep=self._sleep)
        seen: list[tuple[int, int, str]] = []

        async def progress(done: int, total: int, username: str) -> None:
            seen.append((done, total, username))

        result = await enricher.fetch_many(["a", "b"], progress)
        self.assertEqual(result, {})
        self.assertEqual(scanner.calls, ["a"])
        self.assertEqual(seen, [(1, 2, "a")])
        self.assertIn("FloodWaitError", enricher.last_error)


class FilterResultsTest(unittest.TestCase):
    def test_hides_nft_rich_and_high_rating(self):
        results = [
            item("rich", "1"),
            item("high", "2"),
            item("ok", "3"),
            item("unknown", "4"),
        ]
        profiles = {
            "rich": Profile(username="rich", nft_gifts=4, level=1),
            "high": Profile(username="high", nft_gifts=1, level=3),
            "ok": Profile(username="ok", nft_gifts=3, level=2),
        }

        kept, stats = filter_results(results, profiles, 3, 2)

        self.assertEqual([entry.owner for entry in kept], ["ok", "unknown"])
        self.assertEqual(stats.checked, 4)
        self.assertEqual(stats.hidden_nft, 1)
        self.assertEqual(stats.hidden_rating, 1)
        self.assertEqual(stats.unknown, 1)

    def test_regular_gifts_do_not_matter(self):
        # В профиле нет обычных подарков, поэтому учитываются только NFT.
        kept, stats = filter_results(
            [item("u")], {"u": Profile(username="u", nft_gifts=0)}, 3, 2
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(stats.hidden_nft, 0)
