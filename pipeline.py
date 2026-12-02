"""Какие предметы ещё не показывались в готовой выдаче."""

from __future__ import annotations

from typing import Iterable, Mapping

from nft_parser import NftItem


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
