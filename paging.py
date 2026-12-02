"""Нарезка выдачи на страницы без выхода за границы."""

from __future__ import annotations

import math
from typing import Sequence, TypeVar

T = TypeVar("T")


def page_slice(items: Sequence[T], page: int, per_page: int) -> tuple[list[T], int, int]:
    """Возвращает (строки страницы, безопасный номер страницы, всего страниц).

    Номер страницы всегда зажимается в [0, pages - 1]. Поэтому клик по ▶️ на
    последней странице или по ◀️ на первой просто остаётся на месте, а не
    ломает состояние.
    """
    if per_page <= 0:
        raise ValueError("per_page должен быть больше нуля")
    total = len(items)
    pages = max(1, math.ceil(total / per_page))
    safe_page = max(0, min(int(page), pages - 1))
    start = safe_page * per_page
    return list(items[start : start + per_page]), safe_page, pages


def next_page(page: int, delta: int, pages: int) -> int:
    """Сдвигает страницу на delta и не выпускает её за пределы."""
    return max(0, min(int(page) + int(delta), max(0, pages - 1)))
