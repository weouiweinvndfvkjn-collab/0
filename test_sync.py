"""Тесты синхронизации с GitHub (без реальной сети). Запуск: python -m unittest test_sync -v"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from blacklist import Blacklist
from github_sync import GithubSync


class FakeResponse:
    def __init__(self, status: int = 200, data=None, text: str = "{}"):
        self.status = status
        self._data = data or {}
        self._text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self):
        return self._data

    async def text(self):
        return self._text


class FakeSession:
    def __init__(self):
        self.puts: list[dict] = []

    @property
    def closed(self) -> bool:
        return False

    def put(self, url, json=None):
        self.puts.append(json or {})
        return FakeResponse(200, {"content": {"sha": "new-sha"}})


class SyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.blacklist = Blacklist(self.dir / "blacklist.txt")
        await self.blacklist.add(["alpha", "beta"])

        self.session = FakeSession()
        self.remote: tuple = (None, None)
        self.sync = GithubSync(
            self.blacklist,
            repo="owner/repo",
            token="token",
            state_path=self.dir / "state",
        )

        async def fake_fetch():
            return self.remote

        async def fake_http():
            return self.session

        self.sync._fetch = fake_fetch  # type: ignore[method-assign]
        self.sync._http = fake_http  # type: ignore[method-assign]

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_push_creates_file(self):
        ok = await self.sync.push("test")
        self.assertTrue(ok)
        self.assertEqual(len(self.session.puts), 1)
        self.assertEqual(self.session.puts[0]["branch"], "main")
        self.assertEqual(self.session.puts[0]["message"], "test")
        self.assertTrue((self.dir / "state").exists())

    async def test_push_skips_when_equal(self):
        self.remote = (self.blacklist.render(), "sha")
        ok = await self.sync.push("test")
        self.assertTrue(ok)
        self.assertEqual(self.session.puts, [])

    async def test_pull_adds_new_names(self):
        self.remote = ("# Черный список пользователей\nalpha\nbeta\ngamma\n", "sha")
        changed = await self.sync.pull()
        self.assertTrue(changed)
        self.assertIn("gamma", self.blacklist)
        self.assertEqual(len(self.blacklist), 3)

    async def test_pull_removes_names(self):
        self.remote = ("# Черный список пользователей\nalpha\n", "sha")
        changed = await self.sync.pull()
        self.assertTrue(changed)
        self.assertNotIn("beta", self.blacklist)
        self.assertEqual(len(self.blacklist), 1)

    async def test_pull_ignores_empty_remote(self):
        self.remote = ("# Черный список пользователей\n", "sha")
        changed = await self.sync.pull()
        self.assertIsNone(changed)
        self.assertEqual(len(self.blacklist), 2)

    async def test_pull_no_changes(self):
        self.remote = (self.blacklist.render(), "sha")
        changed = await self.sync.pull()
        self.assertFalse(changed)

    async def test_disabled_without_token(self):
        disabled = GithubSync(self.blacklist, repo="owner/repo", token="")
        self.assertFalse(disabled.enabled)
        self.assertFalse(await disabled.push())
        self.assertIsNone(await disabled.pull())

    async def test_push_refuses_to_wipe_remote(self):
        empty = Blacklist(self.dir / "empty.txt")
        other = GithubSync(
            empty,
            repo="owner/repo",
            token="token",
            state_path=self.dir / "state2",
        )
        other._fetch = self.sync._fetch  # type: ignore[method-assign]
        other._http = self.sync._http  # type: ignore[method-assign]
        self.remote = (self.blacklist.render(), "sha")

        ok = await other.push("test")
        self.assertFalse(ok)
        self.assertEqual(self.session.puts, [])

    async def test_initial_sync_restores_empty_local(self):
        empty = Blacklist(self.dir / "empty2.txt")
        other = GithubSync(
            empty,
            repo="owner/repo",
            token="token",
            state_path=self.dir / "state3",
        )
        other._fetch = self.sync._fetch  # type: ignore[method-assign]
        other._http = self.sync._http  # type: ignore[method-assign]
        self.remote = (self.blacklist.render(), "sha")

        await other.initial_sync()
        self.assertEqual(len(empty), 2)
        self.assertEqual(self.session.puts, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
