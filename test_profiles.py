"""Тесты кэша профилей и правил фильтрации."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from profiles import Profile, ProfileStore, filter_reason, format_profile


class FilterReasonTest(unittest.TestCase):
    def test_more_than_three_nft_gifts_hidden(self):
        self.assertEqual(filter_reason(Profile(nft_gifts=4), 3, 2), "nft")

    def test_three_nft_gifts_allowed(self):
        self.assertIsNone(filter_reason(Profile(nft_gifts=3), 3, 2))

    def test_rating_above_second_level_hidden(self):
        self.assertEqual(filter_reason(Profile(level=3), 3, 2), "rating")

    def test_second_level_allowed(self):
        self.assertIsNone(filter_reason(Profile(level=2), 3, 2))

    def test_negative_level_allowed(self):
        self.assertIsNone(filter_reason(Profile(level=-1), 3, 2))

    def test_unknown_profile_is_not_hidden(self):
        # Один сбой API не должен вычищать всю выдачу.
        self.assertIsNone(filter_reason(None, 3, 2))
        self.assertIsNone(filter_reason(Profile(error="timeout"), 3, 2))

    def test_nft_limit_wins_over_rating(self):
        self.assertEqual(filter_reason(Profile(nft_gifts=10, level=9), 3, 2), "nft")


class FormatProfileTest(unittest.TestCase):
    def test_nft_and_rating(self):
        text = format_profile(
            Profile(nft_gifts=2, level=1, stars=238, next_level_stars=5000)
        )
        self.assertIn("🎁 2 NFT", text)
        self.assertIn("🏅 238/5000", text)
        self.assertIn("ур. 1", text)

    def test_regular_gifts_are_not_shown(self):
        # В Profile нет поля обычных подарков — в строке только NFT.
        text = format_profile(Profile(nft_gifts=0, level=0, stars=0))
        self.assertIn("🎁 0 NFT", text)
        self.assertNotIn("подар", text.casefold())

    def test_empty_profile_has_no_suffix(self):
        self.assertEqual(format_profile(None), "")


class ProfileStoreTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "profiles.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def test_roundtrip(self):
        store = ProfileStore(self.path)
        store.set(
            Profile(
                username="User",
                nft_gifts=2,
                level=1,
                stars=238,
                next_level_stars=5000,
                checked_at=100.0,
            )
        )
        await store.save()

        other = ProfileStore(self.path)
        profile = other.get("@user")
        self.assertIsNotNone(profile)
        assert profile is not None
        self.assertEqual(profile.nft_gifts, 2)
        self.assertEqual(profile.level, 1)
        self.assertEqual(profile.stars, 238)
        self.assertEqual(profile.next_level_stars, 5000)

    def test_fresh_by_ttl(self):
        profile = Profile(username="u", checked_at=100.0)
        self.assertTrue(ProfileStore.is_fresh(profile, 3600, 600, now=200.0))
        self.assertFalse(ProfileStore.is_fresh(profile, 3600, 600, now=4000.0))

    def test_error_retried_sooner(self):
        profile = Profile(username="u", checked_at=100.0, error="timeout")
        self.assertTrue(ProfileStore.is_fresh(profile, 3600, 600, now=500.0))
        self.assertFalse(ProfileStore.is_fresh(profile, 3600, 600, now=800.0))

    async def test_save_keeps_profiles_from_other_process(self):
        first = ProfileStore(self.path)
        second = ProfileStore(self.path)
        first.set(Profile(username="first", nft_gifts=1, checked_at=1.0))
        await first.save()
        second.set(Profile(username="second", nft_gifts=2, checked_at=1.0))
        await second.save()

        third = ProfileStore(self.path)
        self.assertEqual(third.get("first").nft_gifts, 1)  # type: ignore[union-attr]
        self.assertEqual(third.get("second").nft_gifts, 2)  # type: ignore[union-attr]
