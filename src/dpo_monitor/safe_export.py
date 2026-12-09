"""Защита выгрузок от формул (CSV/Excel injection).

Тексты вакансий приходят с внешнего портала. Строка, которая начинается с «=», «+», «@» или «-», в Excel
выполняется как формула, а openpyxl сохраняет её в книгу с типом формулы. Такие строки выгружаются как текст.
"""
from __future__ import annotations

import re

FORMULA_START = ("=", "+", "@", "\t", "\r")
NUMBER = re.compile(r"^-\s*\d[\d\s]*([.,]\d+)?\s*%?$")


def looks_like_formula(value) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if value.startswith(FORMULA_START):
        return True
    # «-5» и «-1,5 %» – числа, «-СУММ(...)» и «-1+A1» – формулы
    return value.startswith("-") and not NUMBER.match(value)


def csv_cell(value):
    """Значение для CSV. Апостроф впереди Excel показывает как признак текста, формула не выполняется."""
    return "'" + value if looks_like_formula(value) else value


class SafeCsvWriter:
    """Обёртка над csv.writer, экранирующая строки, похожие на формулы."""

    def __init__(self, writer) -> None:
        self._writer = writer

    def writerow(self, row) -> None:
        self._writer.writerow([csv_cell(v) for v in row])


def xlsx_cell(sheet, value):
    """Значение для книги в режиме write_only. Строка, похожая на формулу, записывается с типом «текст»."""
    if not looks_like_formula(value):
        return value
    from openpyxl.cell import WriteOnlyCell

    cell = WriteOnlyCell(sheet, value=value)
    cell.data_type = "s"
    return cell


def neutralize_formulas(book) -> int:
    """Обычная книга openpyxl. Все ячейки с типом формулы переводятся в текст. Отчёты формул не содержат,
    поэтому формула в ячейке может прийти только из данных."""
    changed = 0
    for sheet in book.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"
                    changed += 1
    return changed
