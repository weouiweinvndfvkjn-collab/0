"""Парсер страниц поиска NFT (выдача бота-поисковика) и фильтр по чёрному списку."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Строка-пункт с NFT:
# • Myth Mask #77014 (https://t.me/nft/MythMask-77014) (burned)
BULLET_RE = re.compile(r"^\s*[•·●∙▪▫‣⁃\-*]\s+(?P<body>.+)$")
ITEM_RE = re.compile(
    r"^(?P<name>.+?)\s*[#№]\s*(?P<number>\d+)\s*"
    r"(?:\((?P<link>https?://t\.me/nft/[^)\s]+)\))?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
PAGE_MARKER_RE = re.compile(
    r"Результаты поиска|Владелец\s*[:：]|Модель\s*[:：]|Узор\s*[:：]",
    re.IGNORECASE,
)
OWNER_RE = re.compile(r"^\s*Владелец\s*[:\-]\s*(?P<value>.+?)\s*$", re.IGNORECASE)
BARE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 .'’&+\-]*$")
LOOSE_ITEM_RE = re.compile(r"^(?P<name>[^#№]{1,80}?)\s*[#№]\s*(?P<number>\d{1,12})(?P<rest>.*)$")
LOOSE_BULLET_RE = re.compile(r"^\s*(?:[•·●∙▪▫‣⁃*\-—–]+|\d{1,3}[.)])\s*")
BURNED_RE = re.compile(r"\(\s*burned\s*\)|🔥", re.IGNORECASE)
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
AT_RE = re.compile(r"@([A-Za-z0-9_]{3,32})")
TG_LINK_RE = re.compile(r"t\.me/([A-Za-z0-9_]{3,32})(?:[/?#]|$)", re.IGNORECASE)


@dataclass
class NftItem:
    """Один NFT из выдачи."""

    name: str
    number: str
    link: str
    owner: str | None = None
    burned: bool = False

    @property
    def key(self) -> str:
        """Уникальный ключ предмета (ссылка)."""
        return self.link.lower()

    @property
    def display(self) -> str:
        """Строка в том виде, в котором её ждёт пользователь."""
        line = f"• {self.name} #{self.number} ({self.link})"
        if self.owner:
            line += f" @{self.owner}"
        return line


@dataclass
class FilterStats:
    """Счётчики для отчёта «что скрыли»."""

    total: int = 0
    unique: int = 0
    duplicates: int = 0
    burned: int = 0
    no_owner: int = 0
    blacklisted: int = 0
    duplicate_owners: int = 0

    @property
    def kept(self) -> int:
        return self.unique - self.burned - self.no_owner - self.blacklisted - self.duplicate_owners


def collect_owners(items: list[NftItem]) -> list[str]:
    """Уникальные владельцы в порядке появления (без учёта регистра)."""
    seen: set[str] = set()
    owners: list[str] = []
    for item in items:
        if not item.owner:
            continue
        key = item.owner.casefold()
        if key in seen:
            continue
        seen.add(key)
        owners.append(item.owner)
    return owners


def _extract_username(value: str) -> str | None:
    """Достаёт username из значения строки «Владелец: ...»."""
    value = (value or "").strip()
    if not value:
        return None

    match = AT_RE.search(value)
    if match:
        return match.group(1)

    match = TG_LINK_RE.search(value)
    if match and match.group(1).lower() != "nft":
        return match.group(1)

    token = value.split()[0].strip("()[]<>,;")
    if USERNAME_RE.match(token):
        return token
    return None


def build_nft_link(name: str, number: str) -> str:
    """Собирает ссылку из названия и номера: Myth Mask #159665 → .../MythMask-159665."""
    slug = re.sub(r"[^0-9A-Za-z]", "", name or "")
    if not slug:
        return ""
    return f"https://t.me/nft/{slug}-{number}"


def normalize_text(text: str) -> str:
    """Убирает невидимые символы и неразрывные пробелы из скопированного текста."""
    text = (text or "").replace("\u00a0", " ").replace("\u202f", " ").replace("\u2007", " ")
    return re.sub(r"[\u200b\u200e\u200f\ufeff]", "", text)


def _looks_like_gift_name(name: str) -> bool:
    if not name or len(name) > 64:
        return False
    if not re.match(r"[A-Za-z]", name):
        return False
    if not re.search(r"[^\W\d_]", name):
        return False
    if any(char in name for char in ":;="):
        return False
    lowered = name.lower()
    if "http" in lowered or "t.me" in lowered:
        return False
    return True


def _parse_loose(text: str) -> list[NftItem]:
    """Запасной разбор: ловит «🎁 Myth Mask #159665» и прочие вольные форматы."""
    items: list[NftItem] = []
    current: NftItem | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        body = LOOSE_BULLET_RE.sub("", line).strip()
        match = LOOSE_ITEM_RE.match(body)
        if match:
            name = re.sub(r"^\W+", "", match.group("name"), flags=re.UNICODE)
            name = re.sub(r"\s+", " ", name).strip()
            if _looks_like_gift_name(name):
                number = match.group("number")
                link = build_nft_link(name, number)
                if link:
                    if current is not None:
                        items.append(current)
                    current = NftItem(
                        name=name,
                        number=number,
                        link=link,
                        burned=bool(BURNED_RE.search(match.group("rest") or "")),
                    )
                    continue

        if current is None:
            continue
        if BURNED_RE.search(line):
            current.burned = True
        owner_match = OWNER_RE.match(line)
        if owner_match:
            current.owner = _extract_username(owner_match.group("value"))

    if current is not None:
        items.append(current)
    return items


def parse_items(text: str) -> list[NftItem]:
    """Возвращает все NFT из текста (одна или несколько страниц подряд)."""
    text = normalize_text(text)
    items: list[NftItem] = []
    current: NftItem | None = None
    page_like = bool(PAGE_MARKER_RE.search(text))

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        body = line
        bullet = BULLET_RE.match(line)
        if bullet:
            body = bullet.group("body").strip()

        match = ITEM_RE.match(body)
        if match:
            name = re.sub(r"^\W+", "", match.group("name"), flags=re.UNICODE).strip()
            has_link = bool(match.group("link"))
            # Без ссылки и без «•» строку принимаем, только если это похоже
            # на чистое название подарка: «Myth Mask #159665».
            bare_item = bool(BARE_NAME_RE.match(name)) and len(name) <= 64
            if not (bullet or has_link or page_like or bare_item):
                match = None

        if match:
            number = match.group("number")
            link = (match.group("link") or "").strip() or build_nft_link(name, number)
            if not link:
                continue

            rest = match.group("rest") or ""
            if current is not None:
                items.append(current)
            current = NftItem(
                name=name,
                number=number,
                link=link,
                burned=bool(BURNED_RE.search(rest)),
            )

            # Владелец может быть и в той же строке: «#123 ... Владелец: @user»
            inline_owner = re.search(r"Владелец\s*[:\-]\s*(.+)$", rest, re.IGNORECASE)
            if inline_owner:
                current.owner = _extract_username(inline_owner.group(1))
            continue

        # Строки, не относящиеся ни к одному предмету, игнорируем.
        if current is None:
            continue

        if BURNED_RE.search(line):
            current.burned = True

        owner_match = OWNER_RE.match(line)
        if owner_match:
            current.owner = _extract_username(owner_match.group("value"))

            # «Владелец: Имя (@user)» — ссылка в тексте тоже подойдёт.
            if current.owner is None:
                link_match = TG_LINK_RE.search(owner_match.group("value"))
                if link_match and link_match.group(1).lower() != "nft":
                    current.owner = link_match.group(1)

    if current is not None:
        items.append(current)

    if not items:
        items = _parse_loose(text)
    return items


def dedupe_items(items: list[NftItem]) -> list[NftItem]:
    """Убирает повторы по ссылке, предпочитая не-burned версию с владельцем."""
    unique: dict[str, NftItem] = {}
    for item in items:
        existing = unique.get(item.key)
        if existing is None:
            unique[item.key] = item
            continue
        if existing.burned and not item.burned:
            unique[item.key] = item
            existing = item
        if not existing.owner and item.owner:
            existing.owner = item.owner
        if item.burned is False:
            existing.burned = False
    return list(unique.values())


def filter_items(items: list[NftItem], blacklist: object) -> tuple[list[NftItem], FilterStats]:
    """Оставляет только не-burned предметы с владельцем вне чёрного списка."""
    stats = FilterStats(total=len(items))
    unique = dedupe_items(items)
    stats.unique = len(unique)
    stats.duplicates = stats.total - stats.unique

    kept: list[NftItem] = []
    seen_owners: set[str] = set()
    for item in unique:
        if item.burned:
            stats.burned += 1
            continue
        if not item.owner:
            stats.no_owner += 1
            continue
        if item.owner in blacklist:  # type: ignore[operator]
            stats.blacklisted += 1
            continue
        owner_key = item.owner.casefold()
        if owner_key in seen_owners:
            # Один и тот же владелец показывается только один раз.
            stats.duplicate_owners += 1
            continue
        seen_owners.add(owner_key)
        kept.append(item)
    return kept, stats
