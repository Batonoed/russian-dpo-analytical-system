"""Прогнозное ядро."""
from __future__ import annotations

import math


def versus(skill: float | None, base: str = "базовой") -> str:
    """Выигрыш модели словами. У ошибки знак читается наоборот, поэтому «+25 %» не показывается."""
    if skill is None or not math.isfinite(skill):
        return "–"
    if abs(skill) < 0.0005:
        return f"как у {base}"
    return f"{'точнее' if skill > 0 else 'хуже'} {base} на " + f"{abs(skill) * 100:.1f} %".replace(".", ",")
