"""Прогнозное ядро на синтетических рядах."""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.forecast.evaluation import (backtest_origins, interval, metrics, relative_error_quantiles,  # noqa: E402
                                             residual_quantiles, run_backtest, truncate)
from dpo_monitor.forecast.features import calendar_frame, daily_key_rate  # noqa: E402
from dpo_monitor.forecast.models import Context, GradientBoosting, Sarimax, SeasonalNaive  # noqa: E402

START, END = date(2026, 1, 1), date(2026, 9, 15)
H = 28


def synthetic(seed=0):
    rng = np.random.default_rng(seed)
    index = pd.date_range(START, END, freq="D")
    calendar = calendar_frame([{"day": date(2026, 5, 11), "day_type": "holiday", "is_workday": False}], START, date(2026, 11, 30))
    weekday_level = np.where(calendar.loc[index, "is_workday"] == 1, 1.0, 0.05)
    series = {}
    for name, level in (("RU", 300), ("77", 40), ("50", 20)):
        trend = np.linspace(1.0, 1.3, len(index))
        series[name] = pd.Series(rng.poisson(level * weekday_level * trend).astype(float), index=index)
    key_rate = daily_key_rate([{"day": date(2025, 12, 1), "rate": 16.5}, {"day": date(2026, 6, 1), "rate": 14.0}],
                              START, date(2026, 11, 30))
    return series, Context(calendar=calendar, key_rate=key_rate)


def test_last_complete_day():
    from datetime import datetime, timezone

    from dpo_monitor.forecast.service import last_complete_day

    # срез 16.09 22:31 МСК, 16.09 ещё неполный
    assert last_complete_day(datetime(2026, 9, 16, 19, 31, tzinfo=timezone.utc)) == pd.Timestamp("2026-09-15")
    # окна среза получены 17.09 02:53 МСК, до публикации за 16.09
    assert last_complete_day(datetime(2026, 9, 16, 23, 53, tzinfo=timezone.utc)) == pd.Timestamp("2026-09-15")
    # сбор 18.09 в 15:00 МСК, 17.09 полный
    assert last_complete_day(datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)) == pd.Timestamp("2026-09-17")


def test_calendar_after_break():
    cal = calendar_frame([], date(2026, 9, 11), date(2026, 9, 15))  # пт, сб, вс, пн, вт
    assert cal["is_workday"].tolist() == [1, 0, 0, 1, 1]
    assert cal["after_break"].tolist() == [0, 0, 0, 1, 0]
    assert cal.loc["2026-09-14", "break_len"] == 2
    assert cal["is_official"].sum() == 0


@pytest.mark.parametrize("model", [SeasonalNaive(), Sarimax(window_days=84), GradientBoosting(window_days=84)],
                         ids=lambda m: m.code)
def test_no_leakage(model):
    """Прогноз не зависит от значений ряда после даты отсчёта."""
    series, context = synthetic()
    origin = pd.Timestamp("2026-08-01")
    before = model.predict(truncate(series, origin), origin, H, context)
    spoiled = {name: y.where(y.index <= origin, y * 10 + 1000) for name, y in series.items()}
    after = model.predict(truncate(spoiled, origin), origin, H, context)
    for name in series:
        np.testing.assert_allclose(before[name], after[name])


def test_sarimax_sparse_series_stays_plausible():
    """На разреженном ряду прогноз остаётся правдоподобным."""
    _, context = synthetic()
    index = pd.date_range("2026-03-01", "2026-08-01", freq="D")
    y = pd.Series(0.0, index=index)
    y.iloc[::17] = 1.0
    y.iloc[::41] = 3.0
    origin = index[-1]
    forecast = Sarimax(window_days=84).predict({"sparse": y}, origin, H, context)["sparse"]
    assert forecast.max() <= max(3 * y.iloc[-84:].max(), 10.0) and forecast.min() >= 0


def test_gbm_spike_in_one_series_does_not_inflate_others():
    """Массовая публикация в малом ряду не завышает прогноз остальных рядов (ограничение цели бустинга)."""
    series, context = synthetic()
    small = series["50"].copy()
    small.loc["2026-06-11":"2026-06-15"] = [300.0, 650.0, 370.0, 240.0, 260.0]
    spiked = {**series, "50": small}
    origin = pd.Timestamp("2026-08-01")
    future = pd.date_range(origin + pd.Timedelta(days=1), periods=H)
    actual = series["RU"].reindex(future).sum()
    capped = GradientBoosting(window_days=140).predict(truncate(spiked, origin), origin, H, context)["RU"].sum()
    uncapped = GradientBoosting(window_days=140, target_cap=None).predict(truncate(spiked, origin), origin, H, context)["RU"].sum()
    assert abs(capped / actual - 1) < 0.2
    assert abs(capped / actual - 1) < abs(uncapped / actual - 1)


def test_backtest_and_metrics():
    series, context = synthetic()
    last = pd.Timestamp(END)
    origins = backtest_origins(last, H, count=3, step=7)
    assert origins[-1] + pd.Timedelta(days=H) == last
    models = [SeasonalNaive(), Sarimax(window_days=84), GradientBoosting(window_days=112)]
    result = run_backtest(models, series, origins, H, context)
    assert len(result) == len(models) * len(series) * len(origins) * H
    assert result["actual"].notna().all() and (result["yhat"] >= 0).all()
    table = metrics(result, series, origins[0])
    total = table[(table["territory"] == "ALL") & (table["bucket"] == "all")].set_index("model")
    # В совокупности рядов модели с календарём лучше базовой
    assert total.loc["sarimax", "wape"] < total.loc["seasonal_naive", "wape"]
    assert total.loc["gbm", "wape"] < total.loc["seasonal_naive", "wape"]
    assert total.loc["sarimax", "skill"] > 0 and abs(total.loc["seasonal_naive", "skill"]) < 1e-9
    ru = table[(table["territory"] == "RU") & (table["bucket"] == "all")].set_index("model")
    assert np.isfinite(ru.loc["sarimax", "mase"])
    assert set(table["bucket"]) == {"1-7", "8-14", "15-21", "22-28", "all"}
    quantiles = residual_quantiles(result)
    low, high = quantiles[("sarimax", "RU", "1-7")]
    assert low <= high


def test_relative_interval_scales_with_level():
    """Интервал по относительным ошибкам растёт вместе с уровнем ряда, абсолютный – нет."""
    backtest = pd.DataFrame({"model": "m", "series": "RU", "origin": pd.Timestamp("2026-08-01"),
                             "horizon": range(1, 101), "day": pd.date_range("2026-08-02", periods=100),
                             "yhat": 100.0, "actual": np.linspace(80, 120, 100)})
    quantiles = relative_error_quantiles(backtest, coverage=0.8)
    low, high = quantiles[("m", "RU")]
    assert low < 0 < high
    narrow, wide = interval(100.0, (low, high)), interval(300.0, (low, high))
    assert wide[1] - wide[0] == pytest.approx(3 * (narrow[1] - narrow[0]))
    assert interval(0.0, (low, high))[0] == 0.0
