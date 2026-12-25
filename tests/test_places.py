"""Место субъекта: первое у самого высокого значения, одинаково в базе, на карте и в отчёте."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dpo_monitor.api.dashboards import _add_places  # noqa: E402
from dpo_monitor.forecast import versus  # noqa: E402


def rows(*values):
    return [{"vacancies_28d": v[0], "dpo_share": v[1]} for v in values]


def test_first_place_for_the_highest_value():
    data = rows((10, 0.1), (10, 0.5), (10, 0.3))
    _add_places(data, "dpo_share")
    assert [r["dpo_share_rank"] for r in data] == [3, 1, 2]
    assert {r["dpo_share_of"] for r in data} == {3}


def test_equal_values_share_a_place():
    data = rows((10, 0.4), (10, 0.4), (10, 0.2))
    _add_places(data, "dpo_share")
    assert [r["dpo_share_rank"] for r in data] == [1, 1, 3]


def test_territory_without_vacancies_is_not_counted():
    data = rows((10, 0.2), (0, None), (0, 0.9))
    _add_places(data, "dpo_share")
    assert [r["dpo_share_rank"] for r in data] == [1, None, None]
    assert data[0]["dpo_share_of"] == 1


def test_database_ranks_from_the_top():
    """Оба расчёта обеспеченности и пересчёт готовых мест идут от большего значения к меньшему."""
    for name in ("05_procedures.sql", "39_rank_from_top.sql"):
        code = (ROOT / "sql" / name).read_text(encoding="utf-8")
        orders = re.findall(r"rank\(\) over \(partition by okved_row_no order by (trained_per_vacancy|trained_per_demand|t / demand)( desc)?\)", code)
        assert len(orders) == 2 and all(o[1] for o in orders), name


def test_smallest_mismatch_takes_the_first_place():
    """Чем ближе структура обучения к спросу, тем выше место."""
    for name in ("05_procedures.sql", "40_mismatch_rank.sql"):
        assert "rank() over (order by mismatch_index) as rn" in (ROOT / "sql" / name).read_text(encoding="utf-8"), name


def test_gain_is_worded():
    """У ошибки прогноза плюс читался бы как рост ошибки."""
    assert versus(0.2491) == "точнее базовой на 24,9 %"
    assert versus(-0.0431) == "хуже базовой на 4,3 %"
    assert versus(0.226, "наивной") == "точнее наивной на 22,6 %"
    assert versus(0) == "как у базовой" and versus(None) == versus(float("nan")) == "–"
