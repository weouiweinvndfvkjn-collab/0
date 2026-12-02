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
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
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
from github_sync import GithubSync
from links import MAX_MESSAGE_LEN, build_chat_url
from messages import MessageStore
from nft_parser import NftItem, collect_owners, filter_items, parse_items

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
MESSAGES = MessageStore(MESSAGE_PATH, legacy_path=BASE_DIR / "data" / "message.txt")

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
VERSION = "1.9"        # показывается в /stats — так видно, что запущена новая версия

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
# aiogram пишет строку на каждое обновление — на хостинге с малым диском
# это быстро раздувает лог контейнера.
logging.getLogger("aiogram.event").setLevel(logging.WARNING)
logger = logging.getLogger("nft-filter-bot")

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
SESSIONS: dict[int, "UserSession"] = {}


@dataclass
class UserSession:
    """Накопленные страницы одного пользователя."""

    user_id: int = 0
    items: dict[str, NftItem] = field(default_factory=dict)
    pages: int = 0
    duplicates: int = 0
    results: list[NftItem] = field(default_factory=list)
    stats: object | None = None
    page: int = 0
    new_added: int = 0
    push_failed: bool = False
    status_message: Message | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def get_session(user_id: int) -> UserSession:
    session = SESSIONS.get(user_id)
    if session is None:
        session = SESSIONS[user_id] = UserSession(user_id=user_id)
    return session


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
    "Команды:\n"
    "/msg текст — задать сообщение для кнопок «✉️ @user» (у каждого своё)\n"
    "/msg — показать текущее сообщение, /msg сброс — очистить\n"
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
    pages = max(1, math.ceil(total / PER_PAGE))
    session.page = max(0, min(session.page, pages - 1))
    chunk = session.results[session.page * PER_PAGE : (session.page + 1) * PER_PAGE]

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
    if session.push_failed:
        lines.append("⚠️ GitHub не обновился, список сохранён локально")
    lines.append("")
    lines.extend(html.escape(item.display) for item in chunk)

    rows: list[list[InlineKeyboardButton]] = []
    message_text = MESSAGES.get(session.user_id)
    for item in chunk:
        if not item.owner:
            continue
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
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🆕 Новый поиск", callback_data="reset")]]
    )
    return text, keyboard


async def prepare_results(session: UserSession) -> tuple[str, InlineKeyboardMarkup]:
    """Фильтрует, добавляет новых владельцев в ЧС и отдаёт первую страницу выдачи."""
    session.results, session.stats = filter_items(list(session.items.values()), blacklist)
    session.page = 0
    session.new_added = 0
    session.push_failed = False

    owners = collect_owners(session.results)
    if owners:
        if sync.enabled:
            async with sync.lock:
                added, _ = await blacklist.add(owners)
                session.push_failed = not await sync.push()
        else:
            added, _ = await blacklist.add(owners)
        session.new_added = len(added)

    if not session.results:
        return empty_results_view(session)
    return results_view(session)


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
            source = " (общее, пока не задал своё)" if MESSAGES.is_default(user_id) else ""
            await message.answer(
                f"💬 Твоё сообщение{source}:\n"
                f"<blockquote>{html.escape(current)}</blockquote>\n\n"
                "Изменить: <code>/msg Новый текст</code>\n"
                "Очистить: <code>/msg сброс</code>",
                parse_mode="HTML",
            )
        else:
            await message.answer(
                "💬 Сообщение пока не задано — у тебя оно своё, "
                "у других пользователей бота своё.\n"
                "Задай его так:\n"
                "<code>/msg Привет! Хочу купить ваш NFT</code>",
                parse_mode="HTML",
            )
        return

    if raw.casefold() in {"сброс", "reset", "clear", "удалить", "-"}:
        MESSAGES.clear(user_id)
        await MESSAGES.save()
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
    await message.answer(
        f"✅ Твоё сообщение сохранено (<b>{len(raw)}</b> символов).\n"
        "Оно подставится только в твои кнопки «✉️ @user», "
        "другим пользователям бота оно не помешает.\n\n"
        f"<blockquote>{html.escape(raw)}</blockquote>",
        parse_mode="HTML",
    )


@router.message(Command("done"))
async def cmd_done(message: Message) -> None:
    session = SESSIONS.get(message.from_user.id)
    if session is None or not session.items:
        await message.answer("Сначала отправь хотя бы одну страницу с NFT.")
        return
    session.status_message = None
    text, keyboard = await prepare_results(session)
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML")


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
    session = SESSIONS.get(message.from_user.id)
    await message.answer(
        f"🚫 ЧС: <b>{len(blacklist)}</b>\n"
        f"📄 Файл: <code>{html.escape(str(BLACKLIST_PATH))}</code>\n"
        f"☁️ GitHub: <code>{html.escape(sync.status())}</code>\n"
        f"🧩 Версия: <b>{VERSION}</b>\n"
        f"📥 В текущем поиске: <b>{len(session.items) if session else 0}</b> NFT",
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

    session = get_session(message.from_user.id)
    async with session.lock:
        if session.results:
            # Начался новый набор — старую выдачу не трогаем, но счётчики обнуляем.
            session.results = []
            session.stats = None
            session.page = 0
            session.status_message = None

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

    text, keyboard = status_view(session)
    if session.status_message is not None:
        try:
            await session.status_message.edit_text(
                text, reply_markup=keyboard, parse_mode="HTML"
            )
            return
        except TelegramBadRequest:
            session.status_message = None
    session.status_message = await message.answer(
        text, reply_markup=keyboard, parse_mode="HTML"
    )


# --------------------------------------------------------------------------- #
#  Кнопки
# --------------------------------------------------------------------------- #

@router.callback_query(F.data == "done")
async def on_done(callback: CallbackQuery) -> None:
    session = SESSIONS.get(callback.from_user.id)
    if session is None or not session.items:
        await callback.answer("Сначала отправь страницы с NFT.", show_alert=True)
        return

    text, keyboard = await prepare_results(session)
    session.status_message = None
    try:
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    except TelegramBadRequest:
        await callback.message.answer(text, reply_markup=keyboard, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("pg:"))
async def on_page(callback: CallbackQuery) -> None:
    session = SESSIONS.get(callback.from_user.id)
    if session is None or not session.results:
        await callback.answer("Список устарел, нажми «Готово» заново.", show_alert=True)
        return

    if callback.data.endswith(":next"):
        session.page += 1
    else:
        session.page -= 1

    text, keyboard = results_view(session)
    try:
        await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data == "all")
async def on_all(callback: CallbackQuery) -> None:
    session = SESSIONS.get(callback.from_user.id)
    if session is None or not session.results:
        await callback.answer("Список устарел, нажми «Готово» заново.", show_alert=True)
        return

    lines = [html.escape(item.display) for item in session.results]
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
    session = SESSIONS.pop(callback.from_user.id, None)
    if session is not None:
        session.items.clear()
        session.results.clear()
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
    if sync.enabled:
        logger.info("GitHub: %s", sync.status())
        await sync.initial_sync()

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
            bot, allowed_updates=dispatcher.resolve_used_update_types()
        )
    finally:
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
