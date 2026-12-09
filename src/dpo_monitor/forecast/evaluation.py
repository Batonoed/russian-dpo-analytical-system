"""Скользящая проверка на расширяющемся окне и метрики.
Модели получают ряды, обрезанные по точке отсчёта, у самой поздней точки весь горизонт уже наблюдался.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from dpo_monitor.forecast.models import Context, future_index

BUCKETS = [(1, 7, "1-7"), (8, 14, "8-14"), (15, 21, "15-21"), (22, 28, "22-28")]


def backtest_origins(last_actual: pd.Timestamp, horizon: int, count: int, step: int) -> list[pd.Timestamp]:
    latest = last_actual - pd.Timedelta(days=horizon)
    return [latest - pd.Timedelta(days=step * k) for k in range(count)][::-1]


def truncate(series: dict[str, pd.Series], origin: pd.Timestamp) -> dict[str, pd.Series]:
    return {name: y.loc[:origin] for name, y in series.items()}


def run_backtest(models, series: dict[str, pd.Series], origins, horizon: int, context: Context, log=None) -> pd.DataFrame:
    records = []
    for number, origin in enumerate(origins, 1):
        history = truncate(series, origin)
        future = future_index(origin, horizon)
        for model in models:
            predictions = model.predict(history, origin, horizon, context)
            for name, yhat in predictions.items():
                actual = series[name].reindex(future).to_numpy(dtype=float)
                for h in range(horizon):
                    records.append((model.code, name, origin, h + 1, future[h], actual[h], float(yhat[h])))
        if log:
            log(f"Проверка на истории, точка отсчёта {number} из {len(origins)} ({origin.date()}) готова")
    return pd.DataFrame.from_records(records, columns=["model", "series", "origin", "horizon", "day", "actual", "yhat"])


def bucket_of(h: int) -> str:
    for low, high, label in BUCKETS:
        if low <= h <= high:
            return label
    return "22-28"


def naive_scale(y: pd.Series, season: int = 7) -> float:
    """Знаменатель MASE – ошибка сезонной наивной модели внутри истории ряда."""
    diffs = (y - y.shift(season)).abs().dropna()
    return float(diffs.mean()) if len(diffs) and diffs.mean() > 0 else np.nan


def metrics(backtest: pd.DataFrame, series: dict[str, pd.Series], first_origin: pd.Timestamp,
            bucket_fn=bucket_of, baseline: str = "seasonal_naive", season: int = 7) -> pd.DataFrame:
    """Метрики по моделям, рядам и корзинам горизонта."""
    frame = backtest.dropna(subset=["actual"]).copy()
    frame["bucket"] = frame["horizon"].map(bucket_fn)
    frame["error"] = frame["yhat"] - frame["actual"]
    scales = {name: naive_scale(y.loc[:first_origin], season) for name, y in series.items()}
    rows = []

    def summarize(part: pd.DataFrame, model: str, territory: str, bucket: str, scale: float | None):
        abs_error = part["error"].abs()
        total = part["actual"].sum()
        rows.append({
            "model": model, "territory": territory, "bucket": bucket, "n": len(part),
            "mae": abs_error.mean(), "rmse": float(np.sqrt((part["error"] ** 2).mean())),
            "wape": abs_error.sum() / total if total > 0 else np.nan,
            "mase": abs_error.mean() / scale if scale and np.isfinite(scale) else np.nan,
            "bias": part["error"].mean(),
        })

    for (model, name), part in frame.groupby(["model", "series"]):
        summarize(part, model, name, "all", scales.get(name))
        for bucket, sub in part.groupby("bucket"):
            summarize(sub, model, name, bucket, scales.get(name))
    for model, part in frame.groupby("model"):
        summarize(part, model, "ALL", "all", None)
        for bucket, sub in part.groupby("bucket"):
            summarize(sub, model, "ALL", bucket, None)

    result = pd.DataFrame(rows)
    base_wape = result[result["model"] == baseline].set_index(["territory", "bucket"])["wape"]
    result["skill"] = [
        1 - r.wape / base_wape.get((r.territory, r.bucket), np.nan)
        if np.isfinite(r.wape) and base_wape.get((r.territory, r.bucket), 0) > 0 else np.nan
        for r in result.itertuples()]
    return result


def weekly_metrics(backtest: pd.DataFrame, baseline: str = "seasonal_naive") -> pd.DataFrame:
    """WAPE недельных сумм."""
    frame = backtest.dropna(subset=["actual"]).copy()
    frame["week"] = (frame["horizon"] - 1) // 7
    sums = frame.groupby(["model", "series", "origin", "week"])[["actual", "yhat"]].sum().reset_index()
    sums["error"] = (sums["yhat"] - sums["actual"]).abs()
    rows = []

    def summarize(part: pd.DataFrame, model: str, territory: str) -> None:
        total = part["actual"].sum()
        rows.append({"model": model, "territory": territory, "n": len(part), "mae": part["error"].mean(),
                     "rmse": float(np.sqrt(((part["yhat"] - part["actual"]) ** 2).mean())),
                     "wape": part["error"].sum() / total if total > 0 else np.nan,
                     "bias": (part["yhat"] - part["actual"]).mean()})

    for (model, name), part in sums.groupby(["model", "series"]):
        summarize(part, model, name)
    for model, part in sums.groupby("model"):
        summarize(part, model, "ALL")
    result = pd.DataFrame(rows)
    base_wape = result[result["model"] == baseline].set_index("territory")["wape"]
    result["skill"] = [1 - r.wape / base_wape.get(r.territory, np.nan)
                       if np.isfinite(r.wape) and base_wape.get(r.territory, 0) > 0 else np.nan
                       for r in result.itertuples()]
    return result


def residual_quantiles(backtest: pd.DataFrame, coverage: float = 0.8, bucket_fn=bucket_of) -> dict[tuple[str, str, str], tuple[float, float]]:
    """Интервал прогноза по квантилям ошибок на истории."""
    low_q, high_q = (1 - coverage) / 2, 1 - (1 - coverage) / 2
    frame = backtest.dropna(subset=["actual"]).copy()
    frame["bucket"] = frame["horizon"].map(bucket_fn)
    frame["residual"] = frame["actual"] - frame["yhat"]
    result = {}
    for (model, name, bucket), part in frame.groupby(["model", "series", "bucket"]):
        result[(model, name, bucket)] = (float(part["residual"].quantile(low_q)), float(part["residual"].quantile(high_q)))
    return result


def relative_error_quantiles(backtest: pd.DataFrame, coverage: float = 0.8) -> dict[tuple[str, str], tuple[float, float]]:
    """Интервал прогноза вакансий по квантилям относительных ошибок ряда на проверке, общим для всех горизонтов.

    Ошибка делится на прогноз (не меньше 1), интервал – yhat + max(yhat, 1) · q. Абсолютные квантили по корзинам
    горизонта (residual_quantiles) брались по 42 точкам ряда и с периода проверки, когда уровень ряда был ниже,
    поэтому при росте ряда интервал 80 % покрывал около 70 % дней. Относительные квантили по 168 точкам ряда
    на прогнозах 20.09–03.12.2026 покрывают 78 % дней по всем рядам и 81 % по РФ.
    """
    low_q, high_q = (1 - coverage) / 2, 1 - (1 - coverage) / 2
    frame = backtest.dropna(subset=["actual"]).copy()
    frame["relative"] = (frame["actual"] - frame["yhat"]) / np.maximum(frame["yhat"], 1.0)
    return {(model, name): (float(part["relative"].quantile(low_q)), float(part["relative"].quantile(high_q)))
            for (model, name), part in frame.groupby(["model", "series"])}


def interval(yhat: float, quantiles: tuple[float, float]) -> tuple[float, float]:
    scale = max(yhat, 1.0)
    low, high = quantiles
    return max(0.0, yhat + scale * low), max(0.0, yhat + scale * high)
