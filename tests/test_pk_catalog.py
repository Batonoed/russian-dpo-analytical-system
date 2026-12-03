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


def print_book() -> bytes:
    """Печатная форма как у сводов 2016–2017 годов. Номер строки объединён на все строки листа её наименования."""
    wb = openpyxl.Workbook()
    wb.active.title = "стр.1"
    wb["стр.1"]["B2"] = "Наименование отчитывающейся организации"
    wb["стр.1"]["D2"] = "Российская Федерация"
    ws = wb.create_sheet("стр.2_3")
    rows = {
        1: {"A": "Раздел 1. Сведения об организации"},
        2: {"A": "1.1. Численность"},
        3: {"E": "Код по ОКЕИ: человек - 792"},
        4: {"A": "Наименование показателей", "C": "№ строки", "D": "Всего", "E": "из них женщины"},
        5: {"A": 1, "C": 2, "D": 3, "E": 4},
        6: {"A": "Численность – всего", "C": "01", "D": 10, "E": 4},
        7: {"A": "в том числе", "C": "02", "D": 6, "E": 1},
        8: {"A": "работники"},
        9: {"A": "Из общей численности"},
        10: {"A": "(из строки 01)"},
        11: {"A": "инвалиды", "C": "03", "D": 2, "E": -1},
        12: {"A": 1, "C": 2, "D": 3, "E": 4},  # повтор нумерации после разрыва страницы
        13: {"A": "иные", "C": "04", "D": 1},
        14: {"A": "1.2. Второй раздел"},
        15: {"A": 1, "C": 2, "D": 3},
        16: {"A": "строка", "C": "01", "D": 5},
    }
    for row, cells in rows.items():
        for col, value in cells.items():
            ws[f"{col}{row}"] = value
    ws.merge_cells("C7:C8")
    ws.merge_cells("C9:C10")
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_print_form_sections_and_names():
    book = parse_workbook(print_book(), "2016.xlsx")
    assert book.territory_name == "Российская Федерация"
    assert sorted(book.sections) == ["1.1", "1.2"]
    s = book.sections["1.1"]
    assert s.title == "Раздел 1. Сведения об организации / 1.1. Численность"
    assert "ОКЕИ" in s.units
    assert s.columns == {3: "Всего", 4: "из них женщины"}
    assert s.rows[2].name == "в том числе работники"  # строки листа внутри объединённого номера
    assert s.rows[3].name == "Из общей численности (из строки 01) инвалиды"  # заголовок группы без номера
    assert 4 in s.rows  # повтор нумерации граф продолжает таблицу
    assert (3, 4, Decimal("-1")) not in s.cells and any("отрицательное" in r for r in s.rejected)
    assert (2, 3, Decimal("6")) in s.cells and book.sections["1.2"].cells == [(1, 3, Decimal("5"))]


def test_workbook_files_single_book_and_zip():
    import zipfile

    from dpo_monitor.etl.sources.minobr_1pk import workbook_files

    assert workbook_files("2014.xlsx", b"data") == [("2014.xlsx", b"data")]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("Своды/Россия.xlsx", b"a")
        z.writestr("Своды/readme.txt", b"b")
    assert [name for name, _ in workbook_files("svod.zip", buffer.getvalue())] == ["Своды/Россия.xlsx"]


def test_match_column_total_subcolumn():
    """«ПК / всего (сумма гр. 5–6)» в старом бланке – та же графа, что «ПК» без подграф в новом."""
    from dpo_monitor.etl.pk_catalog import without_total

    reference = structure({1: "Численность слушателей – всего"},
                          {3: "Всего", 4: "В том числе по программам: / повышения квалификации",
                           5: "В том числе по программам: / профессиональной переподготовки / всего"},
                          [(1, c) for c in (3, 4, 5)])
    target = structure({1: "Численность слушателей – всего"},
                       {3: "Всего", 4: "В том числе по программам: / повышения квалификации / Всего (сумма гр. 5-6)",
                        5: "В том числе по программам: / повышения квалификации / от 16 до 72 часов",
                        7: "В том числе по программам: / профессиональной переподготовки / всего (сумма гр. 8-9)"},
                       [(1, c) for c in (3, 4, 5, 7)])
    assert without_total("ПК / Всего (сумма гр. 5-6)") == without_total("ПК")
    result = match_cells(target, reference)
    assert result[("1.1", 1, 4)] == (("1.1", 1, 4), "label")
    assert result[("1.1", 1, 7)] == (("1.1", 1, 5), "label")
    assert ("1.1", 1, 5) not in result  # подграфа по объёму часов остаётся отдельным показателем


def test_expert_cells_checked_by_names():
    from dpo_monitor.etl.pk_catalog import EXPERT_CELLS, expert_cells

    rows = {("2.1", 1): "Численность лиц, обученных в организации по ДПП - всего (сумма стр. 02, 05, 08)",
            ("2.1", 2): "Из них (строка 01) повысили квалификацию - всего (сумма стр. 03, 04)",
            ("2.1", 5): "Из них (строка 01) прошли профессиональную переподготовку (от 250 до 500 часов) - всего",
            ("2.1", 8): "Из них (строка 01) прошли профессиональную переподготовку (от 500 часов и выше) - всего"}
    cols = {("2.1", 3): "Всего обучено (сумма граф 4-6; 7-8; 13-17; 18-23)"}
    cells = {(s, r, 3) for s, r in rows}
    found = expert_cells({"rows": rows, "cols": cols, "cells": cells}, 2015, {c[1] for c in EXPERT_CELLS})
    assert found == {("2.1", 1, 3): "s2_1_r01_c03", ("2.1", 2, 3): "s2_1_r01_c04",
                     ("2.1", 5, 3): "s2_1_r01_c05", ("2.1", 8, 3): "s2_1_r01_c05"}  # ПП – сумма двух строк
    assert expert_cells({"rows": rows, "cols": cols, "cells": cells}, 2016, {c[1] for c in EXPERT_CELLS}) == {}
    rows[("2.1", 2)] = "Из них прошли стажировку"  # другая строка на том же месте не сопоставляется
    found = expert_cells({"rows": rows, "cols": cols, "cells": cells}, 2015, {c[1] for c in EXPERT_CELLS})
    assert ("2.1", 2, 3) not in found


def test_additivity_of_indicators():
    from dpo_monitor.etl.pk_catalog import is_additive

    assert not is_additive("Учебно-лабораторные здания", "Год первоначального ввода в эксплуатацию (средний)")
    assert not is_additive("Средний возраст машин и оборудования", "Укажите один код")
    assert is_additive("Всего работников", "Средняя численность работников, человек")  # численности складываются
    assert is_additive("Среднегодовая численность обучающихся", "Всего")
    assert is_additive("среднее профессиональное образование", "Всего")


def test_match_renumbered_section_and_loose_labels():
    """Возраст – 2.5 в старом бланке и 2.4 в новом. «ПК – всего» и «ПК», «из них: с присвоением» и «с присвоением»."""
    reference = {"rows": {("2.4", 1): "Численность слушателей – всего", ("2.5", 1): "Лица с ОВЗ",
                          ("1.3", 1): "Программы повышения квалификации"},
                 "cols": {("2.4", 3): "Всего", ("2.4", 4): "Число полных лет / моложе 25 лет", ("2.5", 3): "Всего",
                          ("1.3", 3): "ПП / из них: с присвоением новой квалификации"},
                 "cells": {("2.4", 1, 3), ("2.4", 1, 4), ("2.5", 1, 3), ("1.3", 1, 3)},
                 "sections": {"2.4": {"title": "2.4. Распределение слушателей по возрасту, полу и программам"},
                              "2.5": {"title": "2.5. Обучение лиц с ОВЗ и инвалидов"},
                              "1.3": {"title": "1.3. Сведения об образовательных программах"}}}
    target = {"rows": {("2.5", 1): "Численность слушателей – всего", ("1.3", 1): "Программы повышения квалификации – всего (сумма строк 02, 03)"},
              "cols": {("2.5", 3): "Всего", ("2.5", 4): "Число полных лет / моложе 25 лет",
                       ("1.3", 10): "ПП / с присвое-нием новой квалифи-кации"},
              "cells": {("2.5", 1, 3), ("2.5", 1, 4), ("1.3", 1, 10)},
              "sections": {"2.5": {"title": "Раздел 2 / 2.5. Распределение слушателей по возрасту, полу и программам"},
                           "1.3": {"title": "Раздел 1 / 1.3. Сведения об образовательных программах"}}}
    result = match_cells(target, reference)
    assert result[("2.5", 1, 4)] == (("2.4", 1, 4), "label")
    assert result[("1.3", 1, 10)] == (("1.3", 1, 3), "label")
