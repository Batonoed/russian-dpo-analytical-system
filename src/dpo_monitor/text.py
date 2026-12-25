"""Общие операции с текстом."""
from __future__ import annotations


def fold_case(text: str) -> str:
    """Текст для поиска без учёта регистра и буквы ё. То же делает mart.fold_case в базе."""
    return text.lower().replace("ё", "е")
