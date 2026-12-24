"""Отметка «в пределах погрешности» в отчёте Excel."""
from dpo_monitor.reports import _significance


def test_significance_labels():
    assert _significance({"adj_significant": True}) == "есть"
    assert _significance({"adj_significant": False}) == "в пределах погрешности"
    assert _significance({"adj_significant": None}) == "–"
    assert _significance({}) == "–"
