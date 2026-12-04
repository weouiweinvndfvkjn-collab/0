"""Telegram-бот: собирает страницы поиска NFT и отсеивает владельцев из чёрного списка.

Запуск:  python bot.py   (токен в .env, см. README.md)
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
import os
import re
import time
import uuid
from pathlib import Path

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv

from blacklist import Blacklist, normalize_username
from enrich import Enricher, filter_results
from github_sync import GithubSync
from links import MAX_MESSAGE_LEN, build_chat_url
from messages import MessageStore, resolve_button_text
from nft_parser import collect_owners, filter_items, parse_items
from paging import next_page, page_slice
from pipeline import recover_results as recover_session_results, unseen_items
from profiles import ProfileStore, format_profile
from sessions import SessionStore, UserSession, stored_is_newer
from transfer import merge_results, split_results, transfer_texts
from users import UserDirectory

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", encoding="utf-8")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(part)
    for part in re.split(r"[,\s]+", os.getenv("ADMIN_IDS", ""))
    if part.strip().isdigit()
}

_blacklist_env = os.getenv("BLACKLIST_PATH", "").strip()
BLACKLIST_PATH = Path(_blacklist_env) if _blacklist_env else BASE_DIR / "data" / "blacklist.txt"
if not BLACKLIST_PATH.is_absolute():
    BLACKLIST_PATH = BASE_DIR / BLACKLIST_PATH

MESSAGE_PATH = BASE_DIR / "data" / "messages.json"
MESSAGES = MessageStore(MESSAGE_PATH)

SESSION_PATH = BASE_DIR / "data" / "sessions.json"
SESSIONS_STORE = SessionStore(SESSION_PATH)

USERS_PATH = BASE_DIR / "data" / "users.json"
USERS = UserDirectory(USERS_PATH)

PROFILE_PATH = BASE_DIR / "data" / "profiles.json"
PROFILES = ProfileStore(PROFILE_PATH)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


# --- Проверка владельцев через user-сессию Telegram (Telethon) ---
TG_API_ID = _env_int("TG_API_ID", 0)
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
TG_SESSION = os.getenv("TG_SESSION", "").strip()
ENRICH_ENABLED = os.getenv("ENRICH_ENABLED", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
ENRICH_TTL_HOURS = _env_float("ENRICH_TTL_HOURS", 24.0)
ENRICH_ERROR_TTL_MIN = _env_float("ENRICH_ERROR_TTL_MIN", 10.0)
ENRICH_DELAY = _env_float("ENRICH_DELAY", 1.5)
ENRICH_MAX_NFT_GIFTS = _env_int("ENRICH_MAX_NFT_GIFTS", 3)
ENRICH_MAX_LEVEL = _env_int("ENRICH_MAX_LEVEL", 2)

ENRICHER: Enricher | None = None
ENRICH_STATUS = "выкл"
ENRICH_TASKS: dict[int, asyncio.Task] = {}
ENRICH_GENERATION: dict[int, int] = {}

# --- GitHub: зеркало чёрного списка ---
GITHUB_REPO = os.getenv("GITHUB_REPO", "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip() or "main"
GITHUB_FILE = os.getenv("GITHUB_FILE", "data/blacklist.txt").strip() or "data/blacklist.txt"
try:
    SYNC_PULL_SECONDS = int(os.getenv("SYNC_PULL_SECONDS", "300"))
except ValueError:
    SYNC_PULL_SECONDS = 300

PER_PAGE = 10          # строк на одной странице выдачи
CHUNK_LIMIT = 3500     # запас под лимит Telegram в 4096 символов
VERSION = "2.4"        # показывается в /stats — так видно, что запущена новая версия
# Уникальный номер запущенного процесса. Если в /stats он меняется между
# сообщениями — значит, с одним BOT_TOKEN работают два бота и мешают друг другу.
INSTANCE_ID = uuid.uuid4().hex[:6]
STARTED_AT = time.time()
LAST_SAVE_ERROR = ""
CONFLICTS = 0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
# aiogram пишет строку на каждое обновление — на хостинге с малым диском
# это быстро раздувает лог контейнера.
logging.getLogger("aiogram.event").setLevel(logging.WARNING)
logger = logging.getLogger("nft-filter-bot")


class _ConflictCounter(logging.Handler):
    """Считает конфликты getUpdates: значит, с токеном работает второй бот."""

    def emit(self, record: logging.LogRecord) -> None:
        global CONFLICTS
        try:
            text = record.getMessage().casefold()
        except Exception:
            return
        if "conflict" in text and "getupdates" in text:
            CONFLICTS += 1


logging.getLogger("aiogram").addHandler(_ConflictCounter(level=logging.WARNING))

blacklist = Blacklist(BLACKLIST_PATH)
sync = GithubSync(
    blacklist,
    repo=GITHUB_REPO,
    token=GITHUB_TOKEN,
    branch=GITHUB_BRANCH,
    path=GITHUB_FILE,
    state_path=BASE_DIR / "data" / ".sync_state",
    logger=logger,
)
router = Router()
SESSIONS: dict[int, UserSession] = {}


async def get_session(user_id: int, refresh: bool = True) -> UserSession:
    """Берёт сессию из памяти, подтягивая актуальные данные с диска.

    Диск — источник правды: так переживаем перезапуск и подхватываем
    страницу, если обновление обработал другой процесс. Но если диск
    отстал от памяти (запись не удалась), более свежую копию не затираем.
    """
    session = SESSIONS.get(user_id)
    if session is None:
        session = SESSIONS[user_id] = UserSession(user_id=user_id)

    if refresh:
        stored = await SESSIONS_STORE.load(user_id)
        if stored is not None and stored_is_newer(stored, session):
            session.items = stored.items
            session.pages = stored.pages
            session.duplicates = stored.duplicates
            session.results = stored.results
            session.stats = stored.stats
            session.page = stored.page
            session.new_added = stored.new_added
            session.push_failed = stored.push_failed
            session.message_overrides = stored.message_overrides
            session.added_owners = stored.added_owners
            session.enrich_checked = stored.enrich_checked
            session.enrich_hidden = stored.enrich_hidden
            session.updated_at = stored.updated_at
            session.results_chat_id = stored.results_chat_id
            session.results_message_id = stored.results_message_id
    return session


async def save_session(session: UserSession) -> None:
    global LAST_SAVE_ERROR
    # Время пишем до сохранения: если запись сорвётся, в памяти останется
    # более новый штамп, и диск не перезапишет актуальные данные.
    session.updated_at = time.time()
    try:
        await SESSIONS_STORE.save(session)
        LAST_SAVE_ERROR = ""
    except OSError as exc:
        # Диск может быть переполнен на хостинге — не роняем из-за этого бота.
        LAST_SAVE_ERROR = str(exc)
        logger.warning("Не удалось сохранить сессию: %s", exc)


def recover_results(session: UserSession) -> bool:
    """Пересобирает выдачу из накопленных NFT, если она потерялась.

    Спасает от «Список устарел», когда сессия на диске оказалась старше
    или запись не успела сохраниться, а сами страницы ещё на месте.
    """
    recovered = recover_session_results(
        session.items, session.results, blacklist, session.added_owners
    )
    if recovered is None:
        return bool(session.results)

    session.results, session.stats = recovered
    session.page = 0
    logger.info(
        "Восстановил выдачу пользователя %s: %d NFT",
        session.user_id,
        len(session.results),
    )
    return True


def stale_list_text(session: UserSession) -> str:
    """Текст алерта, по которому видно, какой именно процесс отвечает."""
    detail = (
        f"v{VERSION} · инстанс {INSTANCE_ID} · PID {os.getpid()}\n"
        f"В сессии: {len(session.results)} в выдаче, {len(session.items)} всего."
    )
    if LAST_SAVE_ERROR:
        detail += f"\n⚠️ Запись сессии: {LAST_SAVE_ERROR[:80]}"
    if CONFLICTS:
        detail += f"\n⛔️ Конфликты: {CONFLICTS} — второй бот с тем же токеном."
    return "Список устарел, нажми «Готово» заново.\n" + detail


# --------------------------------------------------------------------------- #
#  Доступ
# --------------------------------------------------------------------------- #

class AccessMiddleware(BaseMiddleware):
    """Если задан ADMIN_IDS — пускает только этих пользователей."""

    async def __call__(self, handler, event, data):
        if ADMIN_IDS:
            user = data.get("event_from_user")
            if user is None or user.id not in ADMIN_IDS:
                if isinstance(event, Message):
                    await event.answer("⛔️ Бот приватный.")
                elif isinstance(event, CallbackQuery):
                    await event.answer("⛔️ Нет доступа.", show_alert=True)
                return None
        return await handler(event, data)


class DirectoryMiddleware(BaseMiddleware):
    """Запоминает username → id, чтобы /transfer мог найти получателя."""

    def __init__(self, directory: UserDirectory) -> None:
        self.directory = directory

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is not None and getattr(user, "username", None):
            if self.directory.remember(
                user.id, user.username, getattr(user, "full_name", "") or ""
            ):
                try:
                    await self.directory.save()
                except OSError as exc:
                    logger.warning("Не удалось сохранить справочник: %s", exc)
        return await handler(event, data)


# --------------------------------------------------------------------------- #
#  Тексты и клавиатуры
# --------------------------------------------------------------------------- #

START_TEXT = (
    "👋 Привет! Я отсеиваю NFT с владельцами из чёрного списка.\n\n"
    "Как пользоваться:\n"
    "1. Отправь мне одну или несколько страниц из бота-поиска "
    "(можно кидать много сообщений подряд).\n"
    "2. Когда закончишь — нажми «✅ Готово».\n"
    "3. Получишь только тех, кого нет в ЧС: по 10 строк на страницу, "
    "листай стрелками ◀️ ▶️.\n"
    "Под каждым владельцем — кнопка «✉️ @user»: она открывает чат "
    "с уже готовым текстом сообщения.\n\n"
    "Важно: каждый новый владелец показывается один раз и сразу "
    "попадает в чёрный список — в следующий раз он уже не появится.\n"
    "Один и тот же пользователь выводится одной строкой, даже если "
    "у него несколько NFT.\n\n"
    "Если включена проверка профилей, после «Готово» появятся 🎁 NFT "
    "и 🏅 рейтинг, а владельцы с >3 NFT-подарков или рейтингом выше "
    "2 уровня будут скрыты.\n\n"
    "Команды:\n"
    "/msg текст — задать сообщение для кнопок «✉️ @user» (у каждого своё)\n"
    "/msg — показать текущее сообщение, /msg сброс — очистить\n"
    "/transfer @user — передать оставшиеся страницы другому аккаунту\n"
    " (он должен хотя бы раз нажать /start)\n"
    "/add @user1 @user2 — добавить в чёрный список\n"
    "/del @user — убрать из чёрного списка\n"
    "/check @user — проверить, есть ли в ЧС\n"
    "/bl — сколько человек в ЧС (можно /bl текст — поиск)\n"
    "/sync — отправить ЧС на GitHub\n"
    "/pull — забрать ЧС с GitHub\n"
    "/reload — перечитать локальный файл ЧС\n"
    "/stats — статистика\n"
    "/done — то же, что кнопка «Готово»"
)

HELP_TEXT = START_TEXT


def status_view(session: UserSession) -> tuple[str, InlineKeyboardMarkup]:
    burned = sum(1 for item in session.items.values() if item.burned)
    no_owner = sum(1 for item in session.items.values() if not item.burned and not item.owner)
    text = (
        f"📥 Принято сообщений: <b>{session.pages}</b>\n"
        f"🎯 Уникальных NFT: <b>{len(session.items)}</b>\n"
        f"🔥 burned: <b>{burned}</b> · без владельца: <b>{no_owner}</b>"
    )
    if session.duplicates:
        text += f"\n🔁 повторов: <b>{session.duplicates}</b>"
    text += "\n\nКидай ещё страницы или жми «✅ Готово»."
    # Маленькая подпись: по ней видно, какой процесс ответил. Если инстанс
    # меняется от сообщения к сообщению — работают два бота с одним токеном.
    text += f"\n<i>v{VERSION} · инстанс {INSTANCE_ID}</i>"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Готово", callback_data="done"),
                InlineKeyboardButton(text="🗑 Сбросить", callback_data="reset"),
            ]
        ]
    )
    return text, keyboard


def results_view(session: UserSession) -> tuple[str, InlineKeyboardMarkup]:
    total = len(session.results)
    chunk, session.page, pages = page_slice(session.results, session.page, PER_PAGE)

    stats = session.stats
    lines = [
        "✅ <b>Готово</b>",
        f"Найдено: <b>{total}</b> · страница <b>{session.page + 1}/{pages}</b>",
    ]
    if stats is not None:
        lines.append(
            "Скрыто: ЧС <b>{}</b> · burned <b>{}</b> · без владельца <b>{}</b>".format(
                getattr(stats, "blacklisted", 0),
                getattr(stats, "burned", 0),
                getattr(stats, "no_owner", 0),
            )
        )
    if session.new_added:
        lines.append(f"🆕 Добавлено в ЧС: <b>{session.new_added}</b>")
    if session.enrich_checked:
        lines.append(
            f"🔎 Проверил профилей: <b>{session.enrich_checked}</b> · "
            f"скрыто: <b>{session.enrich_hidden}</b>"
        )
    if session.push_failed:
        lines.append("⚠️ GitHub не обновился, список сохранён локально")
    lines.append("")
    for item in chunk:
        suffix = format_profile(PROFILES.get(item.owner)) if item.owner else ""
        lines.append(html.escape(item.display + suffix))

    rows: list[list[InlineKeyboardButton]] = []
    # Текущее /msg смотрящего важнее персональных текстов из /transfer:
    # иначе на одной странице кнопки с текстом, а на другой без.
    viewer_message = MESSAGES.get(session.user_id)
    for item in chunk:
        if not item.owner:
            continue
        message_text = resolve_button_text(
            viewer_message, session.message_overrides, item.key
        )
        label = f"✉️ @{item.owner}" if message_text else f"👤 @{item.owner}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label, url=build_chat_url(item.owner, message_text)
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(text="◀️", callback_data="pg:prev"),
            InlineKeyboardButton(text=f"{session.page + 1}/{pages}", callback_data="noop"),
            InlineKeyboardButton(text="▶️", callback_data="pg:next"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="📋 Весь список", callback_data="all"),
            InlineKeyboardButton(text="🆕 Новый поиск", callback_data="reset"),
        ]
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    return "\n".join(lines), keyboard


def empty_results_view(session: UserSession) -> tuple[str, InlineKeyboardMarkup]:
    stats = session.stats
    text = "😕 После фильтрации не осталось ни одного NFT."
    if stats is not None:
        text += (
            "\n\nПроверено уникальных: <b>{}</b>"
            "\nСкрыто: ЧС <b>{}</b> · burned <b>{}</b> · без владельца <b>{}</b>".format(
                getattr(stats, "unique", 0),
                getattr(stats, "blacklisted", 0),
                getattr(stats, "burned", 0),
                getattr(stats, "no_owner", 0),
            )
        )
    if session.enrich_hidden:
        text += f"\n🔎 Скрыто после проверки профилей: <b>{session.enrich_hidden}</b>"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🆕 Новый поиск", callback_data="reset")]]
    )
    return text, keyboard


async def show_results_message(
    bot: Bot,
    session: UserSession,
    text: str,
    keyboard: InlineKeyboardMarkup,
    fallback_chat_id: int,
) -> None:
    """Обновляет сообщение с выдачей, а если его уже нет — присылает новое."""
    if session.results_chat_id and session.results_message_id:
        try:
            await bot.edit_message_text(
                chat_id=session.results_chat_id,
                message_id=session.results_message_id,
                text=text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
            return
        except TelegramBadRequest:
            pass

    sent = await bot.send_message(
        fallback_chat_id, text, reply_markup=keyboard, parse_mode="HTML"
    )
    session.results_chat_id = sent.chat.id
    session.results_message_id = sent.message_id


async def refresh_results_message(bot: Bot, session: UserSession) -> None:
    """Обновляет уже показанную выдачу (например, после смены `/msg`)."""
    if not session.results or not session.results_chat_id or not session.results_message_id:
        return
    text, keyboard = results_view(session)
    try:
        await bot.edit_message_text(
            chat_id=session.results_chat_id,
            message_id=session.results_message_id,
            text=text,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
    except TelegramBadRequest:
        pass


async def prepare_results(session: UserSession) -> tuple[str, InlineKeyboardMarkup]:
    """Добавляет к выдаче только новые NFT и отдаёт страницу с ними.

    Повторное «Готово» ничего не пересобирает: уже показанные владельцы
    успели попасть в ЧС, и повторная фильтрация выкинула бы весь список.
    Поэтому берём только предметы, которых ещё нет в `session.results`.
    """
    candidates = unseen_items(session.items, session.results)
    new_results, new_stats = filter_items(candidates, blacklist)

    if candidates:
        if session.stats is None:
            session.stats = new_stats
        else:
            # Счётчики копим за весь поиск, а не за последнюю пачку страниц.
            for name, value in vars(new_stats).items():
                setattr(session.stats, name, getattr(session.stats, name) + value)
        session.push_failed = False

    if new_results:
        first_new_index = len(session.results)
        session.results.extend(new_results)
        # Показываем страницу, с которой начинаются новые находки.
        session.page = first_new_index // PER_PAGE

        owners = collect_owners(new_results)
        if owners:
            if sync.enabled:
                async with sync.lock:
                    added, _ = await blacklist.add(owners)
                    session.push_failed = not await sync.push()
            else:
                added, _ = await blacklist.add(owners)
            session.new_added += len(added)
            session.added_owners.update(name.casefold() for name in added)

    if not session.results:
        text, keyboard = empty_results_view(session)
    else:
        text, keyboard = results_view(session)
    await save_session(session)
    return text, keyboard


# --------------------------------------------------------------------------- #
#  Проверка владельцев через user-сессию
# --------------------------------------------------------------------------- #

def cancel_enrichment(user_id: int) -> None:
    """Останавливает фоновую проверку профилей для пользователя."""
    ENRICH_GENERATION[user_id] = ENRICH_GENERATION.get(user_id, 0) + 1
    task = ENRICH_TASKS.pop(user_id, None)
    if task is not None and not task.done():
        task.cancel()


def schedule_enrichment(bot: Bot, session: UserSession) -> None:
    """Запускает проверку владельцев в фоне, не блокируя остальные кнопки."""
    if ENRICHER is None or not ENRICHER.ready or not session.results:
        return
    owners = collect_owners(session.results)
    if not owners:
        return

    cancel_enrichment(session.user_id)
    generation = ENRICH_GENERATION[session.user_id]
    task = asyncio.create_task(
        _enrich_worker(bot, session.user_id, generation),
        name=f"enrich-{session.user_id}",
    )
    ENRICH_TASKS[session.user_id] = task


async def _enrich_worker(bot: Bot, user_id: int, generation: int) -> None:
    if ENRICHER is None:
        return
    progress_message: Message | None = None
    final_note = ""
    try:
        session = await get_session(user_id)
        owners = collect_owners(session.results)
        if not owners:
            return

        pending = ENRICHER.needs_fetch(owners) if ENRICHER is not None else 0
        if pending:
            progress_message = await bot.send_message(
                user_id,
                f"🔎 Проверяю владельцев: <b>0/{len(owners)}</b>\n"
                "Смотрю только NFT-подарки и рейтинг.",
                parse_mode="HTML",
            )

        last_edit = 0.0

        async def on_progress(done: int, total: int, username: str) -> None:
            nonlocal last_edit
            if ENRICH_GENERATION.get(user_id) != generation:
                raise asyncio.CancelledError
            if progress_message is None:
                return
            now = time.monotonic()
            if done < total and now - last_edit < 2.0:
                return
            last_edit = now
            try:
                await progress_message.edit_text(
                    f"🔎 Проверяю владельцев: <b>{done}/{total}</b>\n"
                    f"Последний: @{html.escape(username)}\n"
                    "Смотрю только NFT-подарки и рейтинг.",
                    parse_mode="HTML",
                )
            except TelegramBadRequest:
                pass

        profiles = await ENRICHER.fetch_many(owners, on_progress)  # type: ignore[union-attr]
        if ENRICH_GENERATION.get(user_id) != generation:
            return

        session = await get_session(user_id)
        before = len(session.results)
        kept, stats = filter_results(
            session.results,
            profiles,
            ENRICH_MAX_NFT_GIFTS,
            ENRICH_MAX_LEVEL,
        )
        kept_keys = {item.key for item in kept}
        # Скрытых владельцев убираем из «разрешённых»: если выдача потеряется,
        # восстановление не должно возвращать их обратно из ЧС.
        hidden_owners = {
            item.owner.casefold()
            for item in session.results
            if item.owner and item.key not in kept_keys
        }
        session.added_owners.difference_update(hidden_owners)
        session.results = kept
        session.enrich_checked = len(owners)
        session.enrich_hidden += before - len(kept)
        pages = max(1, math.ceil(len(kept) / PER_PAGE))
        session.page = min(session.page, pages - 1)
        await save_session(session)

        if kept:
            text, keyboard = results_view(session)
        else:
            text, keyboard = empty_results_view(session)
        await show_results_message(bot, session, text, keyboard, user_id)

        final_note = (
            f"✅ Проверил профилей: <b>{len(owners)}</b>\n"
            f"Скрыто: 🎁 >{ENRICH_MAX_NFT_GIFTS} NFT — <b>{stats.hidden_nft}</b> · "
            f"🏅 ур. >{ENRICH_MAX_LEVEL} — <b>{stats.hidden_rating}</b>"
        )
        if stats.unknown:
            final_note += f"\n❔ Не удалось проверить: <b>{stats.unknown}</b>"
        if ENRICHER is not None and ENRICHER.last_error:
            final_note += (
                "\n⚠️ Последняя ошибка: "
                f"<code>{html.escape(ENRICHER.last_error[:160])}</code>"
            )
    except asyncio.CancelledError:
        final_note = "⏹ Проверка профилей отменена."
        return
    except Exception as exc:  # noqa: BLE001 - не роняем бота из-за проверки
        logger.exception("Проверка профилей сорвалась")
        final_note = (
            "⚠️ Проверка профилей не удалась: "
            f"<code>{html.escape(str(exc)[:160])}</code>"
        )
    finally:
        if ENRICH_TASKS.get(user_id) is asyncio.current_task():
            ENRICH_TASKS.pop(user_id, None)
        if progress_message is not None:
            try:
                await progress_message.edit_text(
                    final_note or "🔎 Проверка профилей завершена.",
                    parse_mode="HTML",
                )
            except TelegramBadRequest:
                pass


# --------------------------------------------------------------------------- #
#  Команды
# --------------------------------------------------------------------------- #

@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_start(message: Message) -> None:
    await message.answer(START_TEXT)


@router.message(Command("msg"))
async def cmd_msg(message: Message) -> None:
    """Задаёт текст для кнопок-ссылок. У каждого пользователя свой."""
    user_id = message.from_user.id
    current = MESSAGES.get(user_id)

    parts = (message.text or "").split(maxsplit=1)
    raw = parts[1].strip() if len(parts) > 1 else ""

    if not raw:
        if current:
            await message.answer(
                "💬 Твоё сообщение:\n"
                f"<blockquote>{html.escape(current)}</blockquote>\n\n"
                "Изменить: <code>/msg Новый текст</code>\n"
                "Очистить: <code>/msg сброс</code>",
                parse_mode="HTML",
            )
        else:
            await message.answer(
                "💬 У тебя сообщение не задано. Оно своё у каждого "
                "пользователя бота.\n"
                "Задай его так:\n"
                "<code>/msg Привет! Хочу купить ваш NFT</code>",
                parse_mode="HTML",
            )
        return

    if raw.casefold() in {"сброс", "reset", "clear", "удалить", "-"}:
        MESSAGES.clear(user_id)
        await MESSAGES.save()
        await refresh_results_message(message.bot, await get_session(user_id))
        await message.answer(
            "🗑 Твоё сообщение очищено. Кнопки будут просто открывать чат владельца."
        )
        return

    if len(raw) > MAX_MESSAGE_LEN:
        await message.answer(
            f"Слишком длинное сообщение: <b>{len(raw)}</b> символов, "
            f"а максимум — <b>{MAX_MESSAGE_LEN}</b>.\n"
            "Telegram ограничивает длину ссылки, поэтому текст приходится "
            "делать короче.",
            parse_mode="HTML",
        )
        return

    url = build_chat_url("username", raw)
    if len(url) > 4000:
        await message.answer(
            "Сообщение слишком длинное для ссылки Telegram. "
            "Сократи его и попробуй снова."
        )
        return

    MESSAGES.set(user_id, raw)
    await MESSAGES.save()
    await refresh_results_message(message.bot, await get_session(user_id))
    await message.answer(
        f"✅ Твоё сообщение сохранено (<b>{len(raw)}</b> символов).\n"
        "Оно подставится только в твои кнопки «✉️ @user», "
        "другим пользователям бота оно не помешает.\n\n"
        f"<blockquote>{html.escape(raw)}</blockquote>",
        parse_mode="HTML",
    )


@router.message(Command("done"))
async def cmd_done(message: Message) -> None:
    session = await get_session(message.from_user.id)
    if not session.items:
        await message.answer("Сначала отправь хотя бы одну страницу с NFT.")
        return
    session.status_message = None
    text, keyboard = await prepare_results(session)
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
    session.results_chat_id = sent.chat.id
    session.results_message_id = sent.message_id
    await save_session(session)
    schedule_enrichment(message.bot, session)


@router.message(Command("transfer"))
async def cmd_transfer(message: Message) -> None:
    """Передаёт текущую и все следующие страницы другому аккаунту."""
    sender_id = message.from_user.id
    parts = (message.text or "").split(maxsplit=1)
    raw = parts[1].strip() if len(parts) > 1 else ""
    username = normalize_username(raw)

    if not raw or (not username and not raw.isdigit()):
        await message.answer(
            "Используй: <code>/transfer @username</code>\n"
            "Передам текущую страницу и все следующие. "
            "Получатель должен хотя бы раз нажать /start.",
            parse_mode="HTML",
        )
        return

    session = await get_session(sender_id)
    if not session.results and not recover_results(session):
        await message.answer(
            "Сначала получи список: отправь страницы и нажми «✅ Готово» "
            "(или /done)."
        )
        return

    if raw.isdigit():
        target_id = int(raw)
        target_name = USERS.username(target_id) or str(target_id)
    else:
        found = USERS.find(username or raw)
        if found is None:
            await message.answer(
                f"Не знаю, кто такой @{html.escape(username or raw)}.\n"
                "Попроси его один раз открыть бота и нажать /start — "
                "после этого смогу передать ему список.",
                parse_mode="HTML",
            )
            return
        target_id, target_name = found

    if target_id == sender_id:
        await message.answer("Это твой же аккаунт — передавать некому.")
        return
    if ADMIN_IDS and target_id not in ADMIN_IDS:
        await message.answer(
            "Получатель не входит в ADMIN_IDS, поэтому пользоваться ботом "
            "он всё равно не сможет."
        )
        return

    kept, remaining = split_results(
        session.results,
        page_slice(session.results, session.page, PER_PAGE)[1],
        PER_PAGE,
    )
    if not remaining:
        await message.answer("На этой странице уже нет NFT для передачи.")
        return

    # Каждому переданному NFT достаётся тот текст, который был у отправителя:
    # своё /msg получателя на чужой список не распространяется.
    sender_message = MESSAGES.get(sender_id)
    texts = transfer_texts(remaining, session.message_overrides, sender_message)

    recipient = await get_session(target_id)
    old_results = list(recipient.results)
    old_page = recipient.page
    old_overrides = dict(recipient.message_overrides)
    old_added_owners = set(recipient.added_owners)
    old_stats = recipient.stats
    old_new_added = recipient.new_added
    old_push_failed = recipient.push_failed

    def rollback() -> None:
        """Возвращает получателя в исходное состояние, если отправка сорвалась."""
        recipient.results = old_results
        recipient.page = old_page
        recipient.message_overrides = old_overrides
        recipient.added_owners = old_added_owners
        recipient.stats = old_stats
        recipient.new_added = old_new_added
        recipient.push_failed = old_push_failed

    merged, added, first_index = merge_results(old_results, remaining)
    if not added:
        await message.answer(
            f"У @{html.escape(target_name)} уже есть все эти NFT."
        )
        return

    recipient.results = merged
    recipient.page = first_index // PER_PAGE
    for item in added:
        recipient.message_overrides[item.key] = texts[item.key]
        # Эти владельцы уже в ЧС (их добавил отправитель). Помечаем их как
        # «своих», чтобы восстановление выдачи получателя их не выкинуло.
        if item.owner:
            recipient.added_owners.add(item.owner.casefold())
    if not old_results:
        recipient.stats = None
        recipient.new_added = 0
        recipient.push_failed = False

    recipient_text, recipient_keyboard = results_view(recipient)
    try:
        sent = await message.bot.send_message(
            target_id,
            recipient_text,
            reply_markup=recipient_keyboard,
            parse_mode="HTML",
        )
    except TelegramForbiddenError:
        rollback()
        await message.answer(
            f"Не смог написать @{html.escape(target_name)}: "
            "он ещё не запускал бота.\n"
            "Попроси его нажать /start и повтори /transfer."
        )
        return
    except TelegramBadRequest as exc:
        rollback()
        logger.warning("Не удалось передать список: %s", exc)
        await message.answer("Не получилось отправить список получателю. Попробуй ещё раз.")
        return

    recipient.results_chat_id = sent.chat.id
    recipient.results_message_id = sent.message_id
    await save_session(recipient)
    schedule_enrichment(message.bot, recipient)

    total = len(session.results)
    first_page = (total - len(remaining)) // PER_PAGE + 1
    last_page = (total - 1) // PER_PAGE + 1

    session.results = kept
    # Переданные предметы больше не нужны отправителю.
    for item in remaining:
        session.items.pop(item.key, None)
        session.message_overrides.pop(item.key, None)
    if session.results:
        sender_text, sender_keyboard = results_view(session)
    else:
        session.page = 0
        sender_text = "✅ Все NFT переданы. Кидай новые страницы или начни заново."
        sender_keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🆕 Новый поиск", callback_data="reset")]
            ]
        )
    await save_session(session)
    await show_results_message(
        message.bot, session, sender_text, sender_keyboard, message.chat.id
    )

    left_pages = math.ceil(len(session.results) / PER_PAGE) if session.results else 0
    left_text = f"У тебя осталось: <b>{len(session.results)}</b> NFT"
    if left_pages:
        left_text += f" ({left_pages} стр.)"
    await message.answer(
        f"📤 Передал @{html.escape(target_name)}: <b>{len(added)}</b> NFT "
        f"(страницы <b>{first_page}–{last_page}</b>).\n"
        f"{left_text}.",
        parse_mode="HTML",
    )


def _arg_names(message: Message) -> list[str]:
    """username'ы из аргументов команды: /add @a @b, c"""
    parts = (message.text or "").split(maxsplit=1)
    raw = parts[1] if len(parts) > 1 else ""
    names: list[str] = []
    for chunk in re.split(r"[,\s]+", raw):
        username = normalize_username(chunk)
        if username and username.casefold() not in {n.casefold() for n in names}:
            names.append(username)
    return names


@router.message(Command("add"))
async def cmd_add(message: Message) -> None:
    names = _arg_names(message)
    if not names:
        await message.answer(
            "Используй: <code>/add @user1 @user2</code>\n"
            "Можно несколько через пробел или запятую."
        )
        return

    if sync.enabled:
        async with sync.lock:
            added, skipped = await blacklist.add(names)
            pushed = await sync.push()
    else:
        added, skipped = await blacklist.add(names)
        pushed = True

    lines: list[str] = []
    if added:
        lines.append("✅ Добавлено: " + ", ".join(f"@{name}" for name in added))
    if skipped:
        lines.append("🚫 Уже были в ЧС: " + ", ".join(f"@{name}" for name in skipped))
    if not pushed:
        lines.append("⚠️ GitHub не обновился, но локально сохранено.")
    lines.append(f"\nВсего в ЧС: {len(blacklist)}")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("del", "remove"))
async def cmd_del(message: Message) -> None:
    names = _arg_names(message)
    if not names:
        await message.answer("Используй: <code>/del @user</code>")
        return

    if sync.enabled:
        async with sync.lock:
            removed, missing = await blacklist.remove(names)
            pushed = await sync.push()
    else:
        removed, missing = await blacklist.remove(names)
        pushed = True

    lines: list[str] = []
    if removed:
        lines.append("🗑 Убрано: " + ", ".join(f"@{name}" for name in removed))
    if missing:
        lines.append("🤷 Не было в ЧС: " + ", ".join(f"@{name}" for name in missing))
    if not pushed:
        lines.append("⚠️ GitHub не обновился, но локально сохранено.")
    lines.append(f"\nВсего в ЧС: {len(blacklist)}")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("check"))
async def cmd_check(message: Message) -> None:
    names = _arg_names(message)
    if not names:
        await message.answer("Используй: <code>/check @user</code>")
        return
    lines = [
        f"{'🚫 в ЧС' if name in blacklist else '✅ нет в ЧС'} — @{name}" for name in names
    ]
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("bl", "blacklist", "search"))
async def cmd_blacklist(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""

    if not query:
        await message.answer(
            f"🚫 В чёрном списке: <b>{len(blacklist)}</b> пользователей.\n"
            f"📄 Файл: <code>{html.escape(str(BLACKLIST_PATH))}</code>\n\n"
            "Для поиска: <code>/bl часть_ника</code>",
            parse_mode="HTML",
        )
        return

    total = blacklist.count(query)
    found = blacklist.search(query, limit=30)
    if not total:
        await message.answer(
            f"По запросу «{html.escape(query)}» никого нет.", parse_mode="HTML"
        )
        return
    shown = "\n".join(f"• @{html.escape(name)}" for name in found)
    text = f"🔎 Найдено: <b>{total}</b>\n{shown}"
    if total > len(found):
        text += f"\n… и ещё {total - len(found)}"
    await message.answer(text, parse_mode="HTML")


@router.message(Command("reload"))
async def cmd_reload(message: Message) -> None:
    if sync.enabled:
        async with sync.lock:
            count = blacklist.load()
            pushed = await sync.push("Ручное обновление чёрного списка")
    else:
        count = blacklist.load()
        pushed = True

    text = f"🔄 Локальный файл перечитан: <b>{count}</b> записей."
    if not pushed:
        text += "\n⚠️ Отправить на GitHub не получилось."
    await message.answer(text, parse_mode="HTML")


@router.message(Command("sync"))
async def cmd_sync(message: Message) -> None:
    if not sync.enabled:
        await message.answer(
            "Синхронизация с GitHub не настроена.\n"
            "Добавь в .env <code>GITHUB_REPO</code> и <code>GITHUB_TOKEN</code>.",
            parse_mode="HTML",
        )
        return
    async with sync.lock:
        pushed = await sync.push("Обновление чёрного списка из бота")
    if pushed:
        await message.answer(
            f"☁️ Отправлено на GitHub: <b>{len(blacklist)}</b> записей.",
            parse_mode="HTML",
        )
    else:
        await message.answer("⚠️ Не получилось отправить. Проверь токен и интернет.")


@router.message(Command("pull"))
async def cmd_pull(message: Message) -> None:
    if not sync.enabled:
        await message.answer(
            "Синхронизация с GitHub не настроена.\n"
            "Добавь в .env <code>GITHUB_REPO</code> и <code>GITHUB_TOKEN</code>.",
            parse_mode="HTML",
        )
        return
    async with sync.lock:
        changed = await sync.pull()
    if changed is None:
        await message.answer(
            "⚠️ Не получилось забрать список с GitHub.\n"
            "Если есть неотправленные изменения — сначала выполни /sync."
        )
    elif changed:
        await message.answer(
            f"✅ Подтянуто с GitHub. Теперь в ЧС <b>{len(blacklist)}</b> записей.",
            parse_mode="HTML",
        )
    else:
        await message.answer(
            f"🔄 Изменений нет, в ЧС <b>{len(blacklist)}</b> записей.",
            parse_mode="HTML",
        )


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    session = await get_session(message.from_user.id)
    try:
        size = SESSION_PATH.stat().st_size
        saved = time.strftime("%H:%M:%S", time.localtime(SESSION_PATH.stat().st_mtime))
        storage = f"{size} Б, {saved}"
    except OSError:
        storage = "файла нет"
    save_state = "✅ ok"
    if LAST_SAVE_ERROR:
        save_state = f"⚠️ {html.escape(LAST_SAVE_ERROR[:120])}"
    conflict_line = ""
    if CONFLICTS:
        conflict_line = (
            f"\n⛔️ Конфликты поллинга: <b>{CONFLICTS}</b> — "
            "с этим токеном работает второй бот!"
        )
    enrich_line = (
        f"\n🔎 Профили: <code>{html.escape(ENRICH_STATUS)}</code> · "
        f"кэш <b>{len(PROFILES)}</b>"
    )
    if ENRICHER is not None:
        enrich_line += (
            f" · 🎁 ≤{ENRICH_MAX_NFT_GIFTS} NFT · 🏅 ур. ≤{ENRICH_MAX_LEVEL}"
        )
        if ENRICHER.last_error:
            enrich_line += (
                f"\n⚠️ {html.escape(ENRICHER.last_error[:120])}"
            )
    await message.answer(
        f"🚫 ЧС: <b>{len(blacklist)}</b>\n"
        f"📄 Файл: <code>{html.escape(str(BLACKLIST_PATH))}</code>\n"
        f"☁️ GitHub: <code>{html.escape(sync.status())}</code>\n"
        f"🧩 Версия: <b>{VERSION}</b> · инстанс <code>{INSTANCE_ID}</code>\n"
        f"🖥 PID <code>{os.getpid()}</code> · запущен "
        f"{int(time.time() - STARTED_AT)} с назад\n"
        f"💾 Сессия: <code>{html.escape(storage)}</code> · запись: {save_state}\n"
        f"👥 Знаю пользователей: <b>{len(USERS)}</b>\n"
        f"📥 NFT: в поиске <b>{len(session.items)}</b> · "
        f"в выдаче <b>{len(session.results)}</b> · "
        f"страница <b>{session.page + 1}</b>"
        f"{enrich_line}"
        f"{conflict_line}",
        parse_mode="HTML",
    )


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(
        f"👤 Твой ID: <code>{message.from_user.id}</code>\n"
        f"💬 ID чата: <code>{message.chat.id}</code>",
        parse_mode="HTML",
    )


# --------------------------------------------------------------------------- #
#  Приём страниц
# --------------------------------------------------------------------------- #

@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message) -> None:
    items = parse_items(message.text or "")
    if not items:
        logger.info(
            "Не распознал страницу (%d символов): %r",
            len(message.text or ""),
            (message.text or "")[:300],
        )
        await message.answer(
            "Не нашёл здесь NFT 🤔\n"
            "Скинь страницу из бота-поиска целиком — строки вида "
            "«• Myth Mask #123» или «• Myth Mask #123 (https://t.me/nft/…)».\n"
            "Если ссылки нет — соберу её сам из названия и номера."
        )
        return

    session = await get_session(message.from_user.id)
    async with session.lock:
        # Старую готовую выдачу не сбрасываем: пока не нажато «Готово»,
        # по ней можно листать страницы. Следующее «Готово» пересоберёт её
        # из всех накопленных предметов.
        for item in items:
            existing = session.items.get(item.key)
            if existing is None:
                session.items[item.key] = item
                continue
            session.duplicates += 1
            if existing.burned and not item.burned:
                session.items[item.key] = item
                existing = item
            if not existing.owner and item.owner:
                existing.owner = item.owner
        session.pages += 1

    await save_session(session)

    # После каждого принятого текста — отдельное новое сообщение со счётчиком,
    # чтобы было видно, сколько страниц уже принято.
    text, keyboard = status_view(session)
    session.status_message = await message.answer(
        text, reply_markup=keyboard, parse_mode="HTML"
    )


# --------------------------------------------------------------------------- #
#  Кнопки
# --------------------------------------------------------------------------- #

@router.callback_query(F.data == "done")
async def on_done(callback: CallbackQuery) -> None:
    session = await get_session(callback.from_user.id)
    if not session.items:
        await callback.answer("Сначала отправь страницы с NFT.", show_alert=True)
        return

    text, keyboard = await prepare_results(session)
    session.status_message = None
    try:
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        results_message = callback.message
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).casefold():
            # Повторное «Готово» с тем же списком — это не ошибка.
            results_message = callback.message
        else:
            results_message = await callback.message.answer(
                text, reply_markup=keyboard, parse_mode="HTML"
            )
    session.results_chat_id = results_message.chat.id
    session.results_message_id = results_message.message_id
    await save_session(session)
    schedule_enrichment(callback.bot, session)
    await callback.answer()


@router.callback_query(F.data.startswith("pg:"))
async def on_page(callback: CallbackQuery) -> None:
    session = await get_session(callback.from_user.id)
    if not session.results and not recover_results(session):
        await callback.answer(stale_list_text(session), show_alert=True)
        return

    _, current_page, pages = page_slice(session.results, session.page, PER_PAGE)
    delta = 1 if callback.data.endswith(":next") else -1
    session.page = next_page(current_page, delta, pages)

    text, keyboard = results_view(session)
    session.results_chat_id = callback.message.chat.id
    session.results_message_id = callback.message.message_id
    await save_session(session)

    try:
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data == "all")
async def on_all(callback: CallbackQuery) -> None:
    session = await get_session(callback.from_user.id)
    if not session.results and not recover_results(session):
        await callback.answer(stale_list_text(session), show_alert=True)
        return

    lines = [
        html.escape(
            item.display
            + (format_profile(PROFILES.get(item.owner)) if item.owner else "")
        )
        for item in session.results
    ]
    chunks: list[str] = []
    current = ""
    for line in lines:
        candidate = line if not current else current + "\n" + line
        if len(candidate) > CHUNK_LIMIT and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)

    header = f"📋 Полный список: <b>{len(session.results)}</b>"
    for index, chunk in enumerate(chunks):
        prefix = header + "\n\n" if index == 0 else ""
        await callback.message.answer(prefix + chunk, parse_mode="HTML")

    await callback.answer("Отправил 👇")


@router.callback_query(F.data == "reset")
async def on_reset(callback: CallbackQuery) -> None:
    cancel_enrichment(callback.from_user.id)
    SESSIONS.pop(callback.from_user.id, None)
    try:
        await SESSIONS_STORE.delete(callback.from_user.id)
    except OSError as exc:
        logger.warning("Не удалось удалить сессию: %s", exc)
    try:
        await callback.message.edit_text(
            "🗑 Сброшено. Кидай новые страницы.", reply_markup=None
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data == "noop")
async def on_noop(callback: CallbackQuery) -> None:
    await callback.answer()


# --------------------------------------------------------------------------- #
#  Запуск
# --------------------------------------------------------------------------- #

async def main() -> None:
    global ENRICHER, ENRICH_STATUS

    if not BOT_TOKEN:
        raise SystemExit(
            "Не задан BOT_TOKEN.\n"
            f"Создай файл {BASE_DIR / '.env'} со строкой:\n"
            "BOT_TOKEN=123456789:AA...\n"
            "(токен выдаёт @BotFather)"
        )

    count = blacklist.load()
    logger.info("Чёрный список: %s (%d записей)", BLACKLIST_PATH, count)
    logger.info("Версия парсера: %s", VERSION)

    if ENRICH_ENABLED and TG_API_ID and TG_API_HASH and TG_SESSION:
        try:
            from tg_user import UserScanner

            scanner = UserScanner(TG_API_ID, TG_API_HASH, TG_SESSION)
            await scanner.connect()
            ENRICHER = Enricher(
                scanner,
                PROFILES,
                ttl_seconds=ENRICH_TTL_HOURS * 3600,
                error_ttl_seconds=ENRICH_ERROR_TTL_MIN * 60,
                delay=ENRICH_DELAY,
                max_nft_gifts=ENRICH_MAX_NFT_GIFTS,
                max_level=ENRICH_MAX_LEVEL,
            )
            ENRICH_STATUS = f"вкл · @{scanner.me_username}"
            logger.info("Проверка профилей включена: @%s", scanner.me_username)
        except Exception as exc:  # noqa: BLE001 - без проверки бот тоже работает
            ENRICHER = None
            ENRICH_STATUS = f"ошибка: {exc}"
            logger.warning("Проверка профилей выключена: %s", exc)
    else:
        if not ENRICH_ENABLED:
            ENRICH_STATUS = "выкл (ENRICH_ENABLED=0)"
        else:
            ENRICH_STATUS = "выкл (нет TG_API_ID/TG_API_HASH/TG_SESSION)"
        logger.info("Проверка профилей выключена: %s", ENRICH_STATUS)

    if sync.enabled:
        logger.info("GitHub: %s", sync.status())
        await sync.initial_sync()

    router.message.outer_middleware(DirectoryMiddleware(USERS))
    router.callback_query.outer_middleware(DirectoryMiddleware(USERS))
    router.message.outer_middleware(AccessMiddleware())
    router.callback_query.outer_middleware(AccessMiddleware())

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    sync_task: asyncio.Task | None = None

    try:
        me = await bot.get_me()
        logger.info("Бот запущен: @%s (id=%s)", me.username, me.id)
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Инструкция"),
                BotCommand(command="msg", description="Текст для кнопок-ссылок"),
                BotCommand(command="transfer", description="Передать оставшиеся страницы"),
                BotCommand(command="add", description="Добавить в ЧС"),
                BotCommand(command="del", description="Убрать из ЧС"),
                BotCommand(command="check", description="Проверить ЧС"),
                BotCommand(command="bl", description="Список ЧС"),
                BotCommand(command="done", description="Показать результат"),
                BotCommand(command="sync", description="Отправить ЧС на GitHub"),
                BotCommand(command="pull", description="Забрать ЧС с GitHub"),
                BotCommand(command="reload", description="Перечитать файл ЧС"),
                BotCommand(command="stats", description="Статистика"),
            ]
        )
        if sync.enabled and SYNC_PULL_SECONDS > 0:
            sync_task = asyncio.create_task(sync.poll_loop(SYNC_PULL_SECONDS))
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            # Обрабатываем обновления по одному: два быстрых клика по ◀️ ▶️
            # не должны гонять session.page туда-сюда и терять страницы.
            handle_as_tasks=False,
        )
    finally:
        for task in list(ENRICH_TASKS.values()):
            if not task.done():
                task.cancel()
        ENRICH_TASKS.clear()
        if ENRICHER is not None:
            await ENRICHER.close()
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass
        await sync.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
