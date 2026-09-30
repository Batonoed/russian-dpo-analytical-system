"""Контрольные соотношения из подписей бланка 1-ПК 2025 года."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.etl.control_ratios import expand, extract, from_column_caption, from_row_name  # noqa: E402


@pytest.mark.parametrize("text, expected", [
    ("02, 04, 19, 21 – 23, 25, 26, 27", [2, 4, 19, 21, 22, 23, 25, 26, 27]),
    ("02-09", [2, 3, 4, 5, 6, 7, 8, 9]),
    ("9, 10, 11 и 12", [9, 10, 11, 12]),
    ("5, 7, 10, 12 - 14,16 - 18", [5, 7, 10, 12, 13, 14, 16, 17, 18]),
    ("02, 09,11", [2, 9, 11]),
])
def test_expand(text, expected):
    assert expand(text) == expected


def kinds(ratios):
    return [(r.kind, r.target, r.parts) for r in ratios]


def test_row_sum():
    assert kinds(from_row_name("2.1", 1, "Численность слушателей – всего (сумма строк 02, 04, 19, 21 – 23, 25, 26, 27)")) == \
        [("rows_sum", 1, [2, 4, 19, 21, 22, 23, 25, 26, 27])]


def test_row_sum_and_subset_in_one_name():
    ratios = from_row_name("2.1", 12, "педагогические работники (из стр. 04) (сумма строк 13 – 18):")
    assert sorted(kinds(ratios)) == [("row_le", 12, [4]), ("rows_sum", 12, [13, 14, 15, 16, 17, 18])]


def test_from_sum_of_rows_is_subset():
    ratios = from_row_name("2.1", 28, "Из численности слушателей (из суммы строк 02, 04, 19, 21 – 23, 27) имеют образование: среднее")
    assert kinds(ratios) == [("row_le", 28, [2, 4, 19, 21, 22, 23, 27])]


def test_column_sum_with_conjunction():
    assert kinds(from_column_caption("4.3", 3, "Всего (сумма граф 9, 10, 11 и 12)")) == [("cols_sum", 3, [9, 10, 11, 12])]


def test_column_sum_only_from_own_caption():
    # «(сумма граф 11, 12 и 13)» – подпись шапки группы, а не графы 7
    assert from_column_caption("6.3", 7, "Фонд начисленной заработной платы работников, тыс руб / внешних совместителей (сумма граф 11, 12 и 13) / всего") == []


def test_column_subset_from_group_header():
    ratios = from_column_caption("2.1", 8, "Из графы 3 / обучено по модульным программам с вариативным выбором / в том числе по программам: / повышения квалификации")
    assert kinds(ratios) == [("col_le", 8, [3])]


def test_column_from_sum_of_columns_is_subset():
    ratios = from_column_caption("2.3.1", 19, "Из суммы граф 5, 7, 10, 12 – 14, 18 имеют образование: / среднее профессиональное")
    assert kinds(ratios) == [("col_le", 19, [5, 7, 10, 12, 13, 14, 18])]


def test_extract_deduplicates_and_expression():
    rows = [{"section_code": "3.1", "row_no": 1, "name": "Численность работников – всего (сумма строк 02, 06, 17–22)"}]
    cols = [{"section_code": "2.1", "col_no": 3, "caption": "Всего слушателей (сумма граф 4 – 5)"}]
    ratios = extract(rows + rows, cols)
    assert len(ratios) == 2
    assert ratios[0].expression() == "раздел 3.1, строка 01 = сумма строк 02, 06, 17, 18, 19, 20, 21, 22"
    assert ratios[1].code(7) == "cr_v7_s2_1_cols_sum_3"
