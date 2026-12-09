"""Выгрузки не выполняют формулы из внешних данных."""
import csv
import io
import sys
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.safe_export import SafeCsvWriter, csv_cell, looks_like_formula, neutralize_formulas, xlsx_cell  # noqa: E402

ATTACK = '=HYPERLINK("http://example.com","Подробнее")'


def test_formula_detection():
    for value in (ATTACK, "+7(495)", "@SUM(A1)", "-1+A1", "\t=1"):
        assert looks_like_formula(value), value
    for value in ("Медицинская сестра", "-5", "-1,5 %", "- 12 000", "", None, 42, -3.5):
        assert not looks_like_formula(value), value


def test_csv_is_prefixed():
    buffer = io.StringIO()
    SafeCsvWriter(csv.writer(buffer, delimiter=";")).writerow([ATTACK, "Врач", -5, "-5"])
    row = next(csv.reader(io.StringIO(buffer.getvalue()), delimiter=";"))
    assert row == ["'" + ATTACK, "Врач", "-5", "-5"]
    assert csv_cell("Врач") == "Врач"


def test_xlsx_write_only_keeps_text():
    book = openpyxl.Workbook(write_only=True)
    sheet = book.create_sheet("t")
    sheet.append([xlsx_cell(sheet, ATTACK), xlsx_cell(sheet, "Врач"), xlsx_cell(sheet, 5)])
    data = io.BytesIO()
    book.save(data)
    cells = openpyxl.load_workbook(io.BytesIO(data.getvalue()))["t"][1]
    assert cells[0].data_type == "s" and cells[0].value == ATTACK
    assert cells[1].value == "Врач" and cells[2].value == 5


def test_regular_workbook_neutralized():
    book = openpyxl.Workbook()
    book.active.append([ATTACK, "Врач"])
    assert neutralize_formulas(book) == 1
    data = io.BytesIO()
    book.save(data)
    cell = openpyxl.load_workbook(io.BytesIO(data.getvalue())).active["A1"]
    assert cell.data_type == "s" and cell.value == ATTACK
