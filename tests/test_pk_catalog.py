"""Справочник показателей 1-ПК и правило ячеек «Х» в парсере."""
import io
from decimal import Decimal

import openpyxl
from openpyxl.styles import Protection

from dpo_monitor.etl.form1pk import parse_workbook
from dpo_monitor.etl.pk_catalog import _nearest, indicator_code, leaf, match_cells, norm, resolve_unit, short_name


def test_norm_ignores_hyphenation_parentheses_and_yo():
    assert norm("Среднее про-фессиональ-ное образование") == norm("среднее профессиональное образование")
    assert norm("Численность работников – всего (сумма строк 02, 06, 17–22)") == norm("Численность работников – всего (сумма строк 02–14)")
    assert norm("Учёная степень") == norm("ученая степень")
    assert norm(None) == ""


def test_indicator_code_and_names():
    assert indicator_code("2.1", 1, 3) == "s2_1_r01_c03"
    assert indicator_code("3.1", 15, 3, 2019) == "s3_1_r15_c03_v2019"
    assert leaf("Из них / имеют квалификационные категории / высшую") == "высшую"
    assert short_name("Численность слушателей (сумма строк 02, 04)", "Всего / из них / женщины") == "Численность слушателей / из них / женщины"


def test_resolve_unit_prefers_caption_over_section():
    assert resolve_unit("Коды по ОКЕИ: человек – 792", "Обучено", "Всего") == "человек"
    assert resolve_unit("Коды по ОКЕИ: человек – 792, тысяча рублей – 384", "Поступило средств", "Всего, тыс руб") == "тыс. руб."
    assert resolve_unit(None, "Наличие электронной среды (да – 1, нет – 0)", "Значение") == "единиц"


def structure(rows, cols, cells):
    return {"rows": {("1.1", n): v for n, v in rows.items()}, "cols": {("1.1", n): v for n, v in cols.items()},
            "cells": {("1.1", r, c) for r, c in cells}}


def test_match_cells_same_label_leaf_and_new():
    reference = structure(
        {1: "Всего (сумма строк 02–04)", 2: "руководители", 3: "преподаватели", 4: "иной персонал"},
        {3: "Всего", 4: "Из графы 3 / женщины"},
        [(r, c) for r in (1, 2, 3, 4) for c in (3, 4)])
    target = structure(  # перенумерация, новая строка, смена уровней шапки
        {1: "Всего (сумма строк 02, 03, 05)", 2: "руководители", 3: "преподаватели", 4: "научные работники", 5: "иной персонал"},
        {3: "Всего", 4: "из них / женщины"},
        [(r, c) for r in (1, 2, 3, 4, 5) for c in (3, 4)])
    result = match_cells(target, reference)
    assert result[("1.1", 1, 3)] == (("1.1", 1, 3), "same")  # формула в скобках не мешает
    assert result[("1.1", 5, 3)] == (("1.1", 4, 3), "label")
    assert result[("1.1", 2, 4)] == (("1.1", 2, 4), "leaf")
    assert ("1.1", 4, 3) not in result  # новая строка без пары – новый показатель
    targets = [ref for ref, _ in result.values()]
    assert len(targets) == len(set(targets))  # одна ячейка опоры – не больше одной ячейки цели


def test_match_cells_skips_ambiguous_labels_and_x_cells():
    reference = structure({1: "всего", 2: "из них", 3: "из них"}, {3: "Всего"}, [(1, 3), (2, 3), (3, 3)])
    target = structure({1: "всего", 2: "прочие", 4: "из них", 5: "из них"}, {3: "Всего"}, [(1, 3), (4, 3), (5, 3)])
    result = match_cells(target, reference)
    assert set(result) == {("1.1", 1, 3)}  # повторяющееся наименование не сопоставляется по подписи
    reference["cells"].discard(("1.1", 1, 3))  # в опорной версии ячейка – «Х»
    assert match_cells(target, reference) == {}


def test_nearest_reference_version():
    v2021 = {"id": 1, "valid_from_year": 2021, "valid_to_year": 2025}
    v2019 = {"id": 2, "valid_from_year": 2019, "valid_to_year": 2020}
    v2017 = {"id": 3, "valid_from_year": 2017, "valid_to_year": 2018}
    assert _nearest([v2021, v2019], v2017) is v2019  # ближайшая более новая
    assert _nearest([v2019], {"id": 4, "valid_from_year": 2026, "valid_to_year": 2026}) is v2019


def section_book(unlock: set[tuple[int, int]], values: dict[tuple[int, int], object]) -> bytes:
    """Книга с одним разделом, все ячейки защищены, кроме unlock."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Раздел 1.1"
    ws.append(["1.1. Сведения об организации"])
    ws.append(["Коды по ОКЕИ: человек – 792"])
    ws.append(["Наименование показателя", "№ строки", "Всего", "из них женщины"])
    ws.append([1, 2, 3, 4])
    ws.append(["Работники – всего", "01", None, None])
    ws.append(["из них руководители", "02", None, None])
    for (row_no, col_no), value in values.items():
        ws.cell(row=4 + row_no, column=col_no).value = value
    for (row_no, col_no) in unlock:
        ws.cell(row=4 + row_no, column=col_no).protection = Protection(locked=False)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_parser_marks_x_cells_by_protection():
    content = section_book(unlock={(1, 3), (1, 4), (2, 3)}, values={(1, 3): 120, (2, 3): 7})
    section = parse_workbook(content).sections["1.1"]
    assert section.locked == {(2, 4)}  # единственная закрытая ячейка данных – «Х»
    assert section.cells == [(1, 3, Decimal("120")), (2, 3, Decimal("7"))]  # пустое поле ввода не хранится
    assert section.rejected == []


def test_parser_rejects_value_in_x_cell():
    content = section_book(unlock={(1, 3), (1, 4), (2, 3)}, values={(1, 3): 120, (2, 4): 5})
    section = parse_workbook(content).sections["1.1"]
    assert (2, 4, Decimal("5")) not in section.cells
    assert len(section.rejected) == 1 and "ячейке «Х»" in section.rejected[0]


def test_parser_without_markup_has_no_x_cells():
    # Без разметки полей ввода «Х» не определяются
    content = section_book(unlock=set(), values={(1, 3): 120, (2, 4): 5})
    section = parse_workbook(content).sections["1.1"]
    assert section.locked == set()
    assert (2, 4, Decimal("5")) in section.cells
