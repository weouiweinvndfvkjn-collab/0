"""Передача оставшихся страниц другому аккаунту (`/transfer @username`)."""

from __future__ import annotations

from nft_parser import NftItem


def split_results(
    results: list[NftItem], page: int, per_page: int
) -> tuple[list[NftItem], list[NftItem]]:
    """Делит выдачу на (остаётся отправителю, переходит получателю).

    Отправитель сохраняет всё, что было до текущей страницы, а текущая
    страница и все следующие уходят получателю.
    """
    if per_page <= 0:
        raise ValueError("per_page должен быть больше нуля")
    start = max(0, int(page)) * per_page
    return list(results[:start]), list(results[start:])


def transfer_texts(
    items: list[NftItem],
    overrides: dict[str, str],
    sender_message: str | None,
) -> dict[str, str]:
    """Тексты для переданных NFT: что было у отправителя, включая «без текста».

    Пустая строка — важный маркер: у получателя своё /msg, но к переданным
    предметам оно применяться не должно. `None` превращаем в `""`, чтобы
    JSON-сериализация не сделала из него строку «None».
    """
    return {
        item.key: overrides.get(item.key, sender_message) or "" for item in items
    }


def merge_results(
    existing: list[NftItem], incoming: list[NftItem]
) -> tuple[list[NftItem], list[NftItem], int]:
    """Добавляет incoming к existing без повторов.

    Возвращает (итоговый список, реально добавленные, индекс первого нового).
    """
    known = {item.key for item in existing}
    added = [item for item in incoming if item.key not in known]
    first_index = len(existing)
    return list(existing) + added, added, first_index
