"""Месячный контур прогноза и разбор книг Росстата."""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.etl.sources.rosstat_labour import parse_period, parse_sheet  # noqa: E402
from dpo_monitor.forecast.labour import (BLEND, Ets, Naive, SarimaxMonthly, SeasonalNaiveMonthly, build_models,  # noqa: E402
                                         future_months, predict_all, run_backtest)
from dpo_monitor.forecast.evaluation import metrics  # noqa: E402

H = 6


def synthetic(seed: int = 0) -> dict[str, pd.Series]:
    """Месячные ряды с трендом и годовой сезонностью."""
    rng = np.random.default_rng(seed)
    index = pd.date_range("2017-01-01", "2026-07-01", freq="MS")
    season = np.array([1.08, 1.07, 1.05, 1.0, 0.96, 0.94, 0.95, 0.97, 0.98, 1.0, 1.02, 1.05])
    series = {}
    for name, level in (("RU", 3000.0), ("FD-CEN", 600.0)):
        trend = np.linspace(1.0, 0.72, len(index))
        values = level * trend * season[index.month - 1] * rng.normal(1.0, 0.01, len(index))
        series[name] = pd.Series(values, index=index)
    return series


def test_parse_period():
    assert parse_period("ноябрь 2016 - январь 20171)") == date(2017, 1, 1)
    assert parse_period("январь  - март \n2017") == date(2017, 3, 1)
    assert parse_period("май - июль\n 2026") == date(2026, 7, 1)
    assert parse_period("Российская Федерация") is None
    assert parse_period(None) is None


def test_parse_sheet():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "3"
    for _ in range(4):
        sheet.append([None])
    sheet.append([None, "ноябрь 2016 - январь 2017", "декабрь 2016 - февраль 2017"])
    sheet.append(["Российская Федерация", 4176.9, 4213.9])
    sheet.append(["Республика Адыгея", 21.5, None])
    sheet.append(["Архангельская область", 30.0, 31.0])
    sheet.append(["     в том числе: \nНенецкий автономный округ", 1.5, 1.4])
    sheet.append(["Архангельская область без авт. округа", 28.5, 29.6])
    sheet.append(["в том числе:", None, None])
    values, skipped = parse_sheet(workbook, "3")
    assert ("Российская Федерация", date(2017, 1, 1), 4176.9) in values
    assert len([v for v in values if v[0] == "Республика Адыгея"]) == 1
    # «в том числе:» – сам округ, итог «без авт. округа» не загружается
    assert ("Ненецкий автономный округ", date(2017, 1, 1), 1.5) in values
    assert not any("без авт" in v[0] for v in values)
    assert skipped == ["Архангельская область без авт. округа", "в том числе:"]


def test_territory_short_names():
    """Краткие названия Росстата без «– Чувашия»."""
    from dpo_monitor.etl.territories import TerritoryIndex

    class FakeConn:
        def execute(self, query):
            rows = {"territories": [
                {"code": "21", "name": "Чувашская Республика — Чувашия", "kladr_code": None},
                {"code": "86", "name": "Ханты-Мансийский автономный округ — Югра", "kladr_code": None},
                {"code": "89", "name": "Ямало-Ненецкий автономный округ", "kladr_code": None},
                {"code": "83", "name": "Ненецкий автономный округ", "kladr_code": None}],
                "aliases": []}
            return type("R", (), {"fetchall": lambda _: rows["aliases" if "aliases" in query else "territories"]})()

    index = TerritoryIndex(FakeConn())
    assert index.resolve_name("Чувашская Республика") == "21"
    assert index.resolve_name("Ханты-Мансийский автономный округ - Югра") == "86"
    assert index.resolve_name("Ханты-Мансийский автономный округ") == "86"
    # краткая форма не перекрывает другие территории
    assert index.resolve_name("Ненецкий автономный округ") == "83"
    assert index.resolve_name("Ямало-Ненецкий автономный округ") == "89"


def test_future_months():
    future = future_months(pd.Timestamp("2026-07-01"), 3)
    assert list(future) == [pd.Timestamp("2026-08-01"), pd.Timestamp("2026-09-01"), pd.Timestamp("2026-10-01")]


@pytest.mark.parametrize("model", [Naive(), SeasonalNaiveMonthly(), Ets(), SarimaxMonthly()], ids=lambda m: m.code)
def test_no_leakage(model):
    """Прогноз не зависит от значений после точки отсчёта."""
    series = synthetic()
    origin = pd.Timestamp("2025-01-01")
    before = model.predict({n: y.loc[:origin] for n, y in series.items()}, origin, H)
    spoiled = {n: y.where(y.index <= origin, y * 10 + 1000) for n, y in series.items()}
    after = model.predict({n: y.loc[:origin] for n, y in spoiled.items()}, origin, H)
    for name in series:
        np.testing.assert_allclose(before[name], after[name])


def test_short_series_fall_back_to_naive():
    y = pd.Series([10.0, 11.0, 12.0], index=pd.date_range("2026-01-01", periods=3, freq="MS"))
    for model in (Ets(), SarimaxMonthly(), SeasonalNaiveMonthly()):
        np.testing.assert_allclose(model.forecast(y, H), np.repeat(12.0, H))


def test_blend_is_average_of_models():
    series = synthetic()
    origin = pd.Timestamp("2025-06-01")
    predictions = predict_all(build_models(), {n: y.loc[:origin] for n, y in series.items()}, origin, H)
    expected = np.mean([predictions[code]["RU"] for code in ("naive", "ets", "sarimax_m")], axis=0)
    np.testing.assert_allclose(predictions[BLEND]["RU"], expected)


def test_models_beat_naive_on_seasonal_series():
    """Основные модели обгоняют наивную."""
    series = synthetic()
    last = series["RU"].index.max()
    origins = [last - pd.offsets.MonthBegin(H + k) for k in range(12)][::-1]
    backtest = run_backtest(build_models(), series, origins, H)
    table = metrics(backtest, series, origins[0], bucket_fn=lambda h: "1-3" if h <= 3 else "4-6",
                    baseline="naive", season=12)
    total = table[(table["territory"] == "ALL") & (table["bucket"] == "all")].set_index("model")
    assert total.loc["naive", "skill"] == pytest.approx(0.0, abs=1e-9)
    assert total.loc["ets", "wape"] < total.loc["naive", "wape"]
    assert total.loc[BLEND, "wape"] < total.loc["naive", "wape"]
    assert set(table["bucket"]) == {"1-3", "4-6", "all"}
