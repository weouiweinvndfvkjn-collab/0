"""Какие предметы ещё не показывались в готовой выдаче и как её восстановить."""

from __future__ import annotations

from typing import Iterable, Mapping

from nft_parser import FilterStats, NftItem, filter_items


def unseen_items(
    items: Mapping[str, NftItem], results: Iterable[NftItem]
) -> list[NftItem]:
    """Предметы, которых нет в текущей выдаче.

    Нужно, чтобы повторное «Готово» не фильтровало заново уже показанных
    владельцев: они к этому моменту лежат в ЧС, и повторная фильтрация
    вернула бы пустой список.
    """
    shown = {item.key for item in results}
    return [item for item in items.values() if item.key not in shown]


class AllowOwners:
    """Обёртка над ЧС, которая пропускает указанных владельцев.

    После «Готово» бот сам добавляет найденных владельцев в ЧС. Если выдача
    потерялась и её приходится собирать из накопленных страниц заново, эти
    ники нужно считать разрешёнными — иначе список окажется пустым.
    """

    def __init__(self, source: object, allowed: Iterable[str]) -> None:
        self._source = source
        self._allowed = {str(name).casefold() for name in allowed}

    def __contains__(self, name: object) -> bool:
        if str(name).casefold() in self._allowed:
            return False
        return name in self._source  # type: ignore[operator]


def recover_results(
    items: Mapping[str, NftItem],
    results: Iterable[NftItem],
    blacklist: object,
    allowed_owners: Iterable[str],
) -> tuple[list[NftItem], FilterStats] | None:
    """Пересобирает потерянную выдачу из накопленных NFT.

    Возвращает (список, статистика) или None, если восстанавливать нечего.
    """
    if list(results) or not items:
        return None
    recovered, stats = filter_items(
        list(items.values()), AllowOwners(blacklist, allowed_owners)
    )
    if not recovered:
        return None
    return recovered, stats
