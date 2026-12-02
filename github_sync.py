"""Синхронизация чёрного списка с GitHub через Contents API.

Локальный файл — рабочая копия. После каждого /add или /del бот коммитит
`data/blacklist.txt` в репозиторий. Раз в N секунд (если включено) бот
подтягивает изменения, сделанные на GitHub, и команда /pull делает это вручную.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from pathlib import Path
from urllib.parse import quote

import aiohttp

from blacklist import Blacklist, parse_names

API_ROOT = "https://api.github.com"


class GithubSync:
    def __init__(
        self,
        blacklist: Blacklist,
        *,
        repo: str = "",
        token: str = "",
        branch: str = "main",
        path: str = "data/blacklist.txt",
        state_path: Path | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.blacklist = blacklist
        self.repo = repo.strip().strip("/")
        self.token = token.strip()
        self.branch = branch.strip() or "main"
        self.path = path.strip().strip("/") or "data/blacklist.txt"
        self.state_path = state_path
        self.enabled = bool(self.repo and self.token)
        self.lock = asyncio.Lock()
        self.log = logger or logging.getLogger("github-sync")

        self._session: aiohttp.ClientSession | None = None
        self._last: str | None = None
        self._pending = False

    # ------------------------------------------------------------------ #
    #  Служебное
    # ------------------------------------------------------------------ #

    def status(self) -> str:
        if not self.enabled:
            return "выключена (не заданы GITHUB_REPO / GITHUB_TOKEN)"
        return f"{self.repo} · {self.path} · ветка {self.branch}"

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=20),
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "nft-blacklist-bot",
                },
            )
        return self._session

    @property
    def _url(self) -> str:
        return f"{API_ROOT}/repos/{self.repo}/contents/{quote(self.path, safe='/')}"

    def _write_state(self, content: str) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(self._digest(content), encoding="ascii")
        except OSError as exc:
            self.log.debug("Не смог записать состояние синхронизации: %s", exc)

    def _read_state(self) -> str:
        if self.state_path is None or not self.state_path.exists():
            return ""
        try:
            return self.state_path.read_text(encoding="ascii").strip()
        except OSError:
            return ""

    @staticmethod
    def _digest(content: str) -> str:
        return hashlib.sha1(content.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ #
    #  GitHub API
    # ------------------------------------------------------------------ #

    async def _fetch(self) -> tuple[str | None, str | None]:
        """Возвращает (текст файла, sha). (None, None) — файла ещё нет."""
        session = await self._http()
        async with session.get(self._url, params={"ref": self.branch}) as response:
            if response.status == 404:
                return None, None
            body = await response.text()
            if response.status != 200:
                raise RuntimeError(f"GET {response.status}: {body[:200]}")
            data = await response.json()

        content = data.get("content") or ""
        text = base64.b64decode(content).decode("utf-8", errors="replace") if content else ""
        return text, data.get("sha")

    async def push(self, message: str | None = None) -> bool:
        """Отправляет локальный список в репозиторий."""
        if not self.enabled:
            return False

        content = self.blacklist.render()
        for attempt in (1, 2):
            try:
                remote_text, sha = await self._fetch()
                remote_names = parse_names(remote_text or "")
                if not self.blacklist and remote_names:
                    # Защита от случайного затирания списка пустым файлом
                    # (например, бот запущен в папке без data/blacklist.txt).
                    self.log.warning(
                        "GitHub: локальный список пустой, а в репозитории %d ников — отправку отменяю",
                        len(remote_names),
                    )
                    return False
                if remote_text == content:
                    self._last = content
                    self._pending = False
                    self._write_state(content)
                    return True

                payload: dict[str, object] = {
                    "message": message or f"Обновление чёрного списка ({len(self.blacklist)} ников)",
                    "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                    "branch": self.branch,
                }
                if sha:
                    payload["sha"] = sha

                session = await self._http()
                async with session.put(self._url, json=payload) as response:
                    body = await response.text()
                    if response.status in (200, 201):
                        self._last = content
                        self._pending = False
                        self._write_state(content)
                        self.log.info(
                            "GitHub: список обновлён, %d ников", len(self.blacklist)
                        )
                        return True
                    if response.status in (409, 422) and attempt == 1:
                        continue  # устаревший sha — перечитаем и повторим
                    raise RuntimeError(f"PUT {response.status}: {body[:200]}")
            except Exception as exc:  # сеть, токен, права
                if attempt == 2:
                    self._pending = True
                    self.log.warning("GitHub: не удалось обновить список: %s", exc)
                    return False
                await asyncio.sleep(1)
        return False

    async def pull(self) -> bool | None:
        """Подтягивает список из репозитория. None — ошибка, True/False — были ли изменения."""
        if not self.enabled:
            return None
        if self._pending:
            self.log.info("GitHub: есть неотправленные изменения, pull пропущен")
            return None

        try:
            remote_text, sha = await self._fetch()
        except Exception as exc:
            self.log.warning("GitHub: не удалось прочитать список: %s", exc)
            return None

        if remote_text is None:
            self.log.warning("GitHub: файла %s в репозитории нет", self.path)
            return None

        local_text = self.blacklist.render()
        if remote_text == local_text:
            self._last = local_text
            self._write_state(local_text)
            return False

        if not parse_names(remote_text) and len(self.blacklist):
            self.log.warning("GitHub: удалённый файл пустой — не применяю, чтобы не потерять список")
            return None

        added, removed = await self.blacklist.replace(remote_text)
        self._last = self.blacklist.render()
        self._pending = False
        self._write_state(self._last)
        if added or removed:
            self.log.info(
                "GitHub: подтянуты изменения (+%d / -%d), всего %d",
                len(added),
                len(removed),
                len(self.blacklist),
            )
        return bool(added or removed)

    # ------------------------------------------------------------------ #
    #  Жизненный цикл
    # ------------------------------------------------------------------ #

    async def initial_sync(self) -> None:
        """При старте: если локальный файл менялся вручную — отправляем его,
        иначе забираем возможные правки с GitHub."""
        if not self.enabled:
            return

        async with self.lock:
            if not self.blacklist:
                # Локальный файл пустой (свежий клон, другая папка) —
                # сначала пробуем восстановить список из GitHub.
                if await self.pull() is None:
                    await self.push("Начальная синхронизация чёрного списка")
                return

            content = self.blacklist.render()
            state = self._read_state()
            if state and state == self._digest(content):
                changed = await self.pull()
                if changed is None:
                    # Файла на GitHub нет или он пустой — восстанавливаем из локального.
                    await self.push("Восстановление файла чёрного списка")
            else:
                await self.push("Начальная синхронизация чёрного списка")

    async def poll_loop(self, interval: int) -> None:
        """Фоновая проверка GitHub раз в interval секунд."""
        while True:
            await asyncio.sleep(max(30, interval))
            try:
                async with self.lock:
                    await self.pull()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # не даём циклу умереть
                self.log.warning("GitHub: ошибка фоновой синхронизации: %s", exc)
