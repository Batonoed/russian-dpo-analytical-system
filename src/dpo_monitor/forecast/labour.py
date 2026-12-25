"""Прогноз месячных показателей рынка труда Росстата по РФ и округам.

Модели – наивная (базовая), сезонная наивная, ETS и SARIMAX на логарифме ряда, а также их среднее.
Проверка, метрики и интервалы те же, что в суточном контуре.
"""
from __future__ import annotations

import logging
import time

import numpy as np
import pandas as pd
from psycopg.types.json import Jsonb

from dpo_monitor.db.pool import connection
from dpo_monitor.forecast import versus
from dpo_monitor.forecast.evaluation import metrics, residual_quantiles
# Общая блокировка, оба контура пишут в одни витрины
from dpo_monitor.forecast.service import ForecastAlreadyRunning, _lock
from dpo_monitor.settings import get_settings

log = logging.getLogger("dpo_monitor.forecast")
BUCKETS = [(1, 3, "1-3"), (4, 6, "4-6")]


def bucket_of(h: int) -> str:
    for low, high, label in BUCKETS:
        if low <= h <= high:
            return label
    return "4-6"


def future_months(origin: pd.Timestamp, horizon: int) -> pd.DatetimeIndex:
    return pd.date_range(origin + pd.offsets.MonthBegin(1), periods=horizon, freq="MS")


class MonthlyModel:
    code: str
    name: str

    def predict(self, series: dict[str, pd.Series], origin: pd.Timestamp, horizon: int, context=None) -> dict[str, np.ndarray]:
        return {name: self.forecast(y.loc[:origin].dropna(), horizon) for name, y in series.items()}

    def forecast(self, y: pd.Series, horizon: int) -> np.ndarray:
        raise NotImplementedError

    @staticmethod
    def _fallback(y: pd.Series, horizon: int) -> np.ndarray:
        return np.repeat(float(y.iloc[-1]), horizon)

    def _plausible(self, values: np.ndarray, y: pd.Series, horizon: int) -> np.ndarray:
        """Прогноз вне утроенного диапазона истории заменяется наивным."""
        if not np.all(np.isfinite(values)) or values.max() > 3 * y.max() or values.min() < 0:
            return self._fallback(y, horizon)
        return values


class Naive(MonthlyModel):
    code, name = "naive", "Наивная"

    def forecast(self, y: pd.Series, horizon: int) -> np.ndarray:
        return self._fallback(y, horizon)


class SeasonalNaiveMonthly(MonthlyModel):
    code, name = "seasonal_naive", "Сезонная наивная"

    def forecast(self, y: pd.Series, horizon: int) -> np.ndarray:
        if len(y) < 12:
            return self._fallback(y, horizon)
        last_year = y.iloc[-12:].to_numpy(dtype=float)
        return np.array([last_year[h % 12] for h in range(horizon)])


class Ets(MonthlyModel):
    code, name = "ets", "ETS"

    def forecast(self, y: pd.Series, horizon: int) -> np.ndarray:
        from statsmodels.tsa.holtwinters import ExponentialSmoothing

        if len(y) < 36 or (y <= 0).any():
            return self._fallback(y, horizon)
        try:
            fit = ExponentialSmoothing(np.log(y.to_numpy(dtype=float)), trend="add", damped_trend=True,
                                       seasonal="add", seasonal_periods=12).fit()
            return self._plausible(np.exp(fit.forecast(horizon)), y, horizon)
        except Exception:  # noqa: BLE001 – сбой подгонки не роняет расчёт
            return self._fallback(y, horizon)


class SarimaxMonthly(MonthlyModel):
    code, name = "sarimax_m", "SARIMAX (месячный)"

    def forecast(self, y: pd.Series, horizon: int) -> np.ndarray:
        from statsmodels.tsa.statespace.sarimax import SARIMAX

        if len(y) < 36 or (y <= 0).any():
            return self._fallback(y, horizon)
        try:
            fit = SARIMAX(np.log(y.to_numpy(dtype=float)), order=(1, 1, 0), seasonal_order=(0, 1, 1, 12)).fit(disp=False)
            return self._plausible(np.exp(np.asarray(fit.forecast(horizon))), y, horizon)
        except Exception:  # noqa: BLE001
            return self._fallback(y, horizon)


BLEND = "blend"
BLEND_OF = ("naive", "ets", "sarimax_m")


def build_models() -> list[MonthlyModel]:
    return [Naive(), SeasonalNaiveMonthly(), Ets(), SarimaxMonthly()]


def predict_all(models: list[MonthlyModel], history: dict[str, pd.Series], origin: pd.Timestamp,
                horizon: int) -> dict[str, dict[str, np.ndarray]]:
    """Прогнозы моделей и их среднее."""
    result = {model.code: model.predict(history, origin, horizon) for model in models}
    result[BLEND] = {name: np.mean([result[code][name] for code in BLEND_OF], axis=0) for name in history}
    return result


def run_backtest(models: list[MonthlyModel], series: dict[str, pd.Series], origins, horizon: int) -> pd.DataFrame:
    """Скользящая проверка, модель видит только месяцы до точки отсчёта."""
    records = []
    for origin in origins:
        history = {name: y.loc[:origin] for name, y in series.items()}
        future = future_months(origin, horizon)
        for code, by_series in predict_all(models, history, origin, horizon).items():
            for name, yhat in by_series.items():
                actual = series[name].reindex(future).to_numpy(dtype=float)
                for h in range(horizon):
                    records.append((code, name, origin, h + 1, future[h], actual[h], float(yhat[h])))
    return pd.DataFrame.from_records(records, columns=["model", "series", "origin", "horizon", "day", "actual", "yhat"])


def load_series(conn, indicator: str, kinds: list[str]) -> dict[str, pd.Series]:
    rows = conn.execute(
        """select v.territory_code, v.period, v.value::float8 as value
             from core.labour_values v join core.territories t on t.code = v.territory_code
            where v.indicator_code = %s and t.kind = any(%s) order by v.period""",
        (indicator, kinds)).fetchall()
    frame = pd.DataFrame(rows, columns=["territory_code", "period", "value"])
    if frame.empty:
        return {}
    frame["period"] = pd.to_datetime(frame["period"])
    index = pd.date_range(frame["period"].min(), frame["period"].max(), freq="MS")
    return {code: part.set_index("period")["value"].reindex(index).astype(float).interpolate(limit_area="inside")
            for code, part in frame.groupby("territory_code")}


def run_labour_forecast(trigger_type: str = "manual", user_id: int | None = None, load_run_id: int | None = None,
                        progress=None) -> list[dict]:
    """Расчёт по каждому показателю рынка труда."""
    cfg = get_settings().labour_forecast
    say = progress or (lambda message: log.info(message))
    if not _lock.acquire(blocking=False):
        raise ForecastAlreadyRunning()
    try:
        with connection("etl") as conn:
            targets = conn.execute(
                "select code, name, unit from core.labour_indicators where is_forecast_target order by code").fetchall()
        return [_run_target(target, cfg, say, trigger_type, user_id, load_run_id) for target in targets]
    finally:
        _lock.release()


def _run_target(target: dict, cfg, say, trigger_type: str, user_id: int | None, load_run_id: int | None) -> dict:
    started = time.monotonic()
    horizon = cfg.horizon_months
    with connection("etl") as conn:
        run_id = conn.execute(
            """insert into meta.forecast_runs (trigger_type, requested_by, load_run_id, target, frequency,
                                               horizon_days, backtest_origins, params)
               values (%s, %s, %s, %s, 'month', %s, %s, %s) returning id""",
            (trigger_type, user_id, load_run_id, target["code"], horizon, cfg.backtest_origins,
             Jsonb(cfg.model_dump()))).fetchone()["id"]
    try:
        summary = _calculate(run_id, target, cfg, say)
    except Exception as exc:
        log.exception("Расчёт прогноза #%s (%s) завершился ошибкой", run_id, target["code"])
        with connection("etl") as conn:
            conn.execute("update meta.forecast_runs set status = 'failed', finished_at = now(), message = %s where id = %s",
                         (f"{type(exc).__name__} – {exc}"[:2000], run_id))
        raise
    summary.update(run_id=run_id, target=target["code"], duration_sec=round(time.monotonic() - started, 1))
    return summary


def _finish(run_id: int, status: str, message: str, **fields) -> dict:
    with connection("etl") as conn:
        conn.execute(
            """update meta.forecast_runs set status = %s, finished_at = now(), message = %s,
                      last_actual_day = coalesce(%s, last_actual_day), series_count = coalesce(%s, series_count),
                      selected_model = coalesce(%s, selected_model)
                where id = %s""",
            (status, message, fields.get("last_actual_day"), fields.get("series_count"),
             fields.get("selected_model"), run_id))
    return {"status": status, "message": message}


def _calculate(run_id: int, target: dict, cfg, say) -> dict:
    horizon = cfg.horizon_months
    with connection("etl") as conn:
        series = load_series(conn, target["code"], cfg.territory_kinds)
    series = {name: y.dropna() for name, y in series.items() if y.notna().sum() >= cfg.min_history_months}
    if not series:
        return _finish(run_id, "insufficient_data",
                       f"Недостаточно истории, нужно не меньше {cfg.min_history_months} месяцев по ряду")

    last_actual = min(y.index.max() for y in series.values())
    series = {name: y.loc[:last_actual] for name, y in series.items()}
    origins = [last_actual - pd.offsets.MonthBegin(horizon + k) for k in range(cfg.backtest_origins)][::-1]
    say(f"{target['name']} – рядов {len(series)}, последний месяц {last_actual.date():%Y-%m}, "
        f"точек отсчёта {len(origins)}, горизонт {horizon} мес.")

    models = build_models()
    backtest = run_backtest(models, series, origins, horizon)
    table = metrics(backtest, series, origins[0], bucket_fn=bucket_of, baseline="naive", season=12)
    total = table[(table["bucket"] == "all") & (table["territory"] == "ALL")].set_index("model")
    if total["wape"].dropna().empty:
        return _finish(run_id, "insufficient_data", "Не удалось оценить качество моделей", last_actual_day=last_actual.date())
    selected_model = total["wape"].dropna().idxmin()
    per_series = table[(table["bucket"] == "all") & (table["territory"] != "ALL")]
    best_by_series = (per_series.dropna(subset=["wape"]).sort_values("wape")
                      .drop_duplicates("territory").set_index("territory")["model"].to_dict())
    quantiles = residual_quantiles(backtest, cfg.interval_coverage, bucket_fn=bucket_of)

    future = future_months(last_actual, horizon)
    forecasts = predict_all(models, series, last_actual, horizon)
    with connection("etl") as conn:
        with conn.cursor().copy(
                """copy mart.forecast_backtest (forecast_run_id, model_code, territory_code, origin_day, horizon, day,
                   actual, yhat) from stdin""") as copy:
            for r in backtest.itertuples(index=False):
                if np.isfinite(r.actual):
                    copy.write_row((run_id, r.model, r.series, r.origin.date(), r.horizon, r.day.date(),
                                    round(float(r.actual), 4), round(float(r.yhat), 4)))
        with conn.cursor().copy(
                """copy mart.forecast_metrics (forecast_run_id, model_code, territory_code, horizon_bucket, n, mae, rmse,
                   wape, mase, bias, skill_vs_baseline) from stdin""") as copy:
            clean = lambda v: None if v is None or not np.isfinite(v) else round(float(v), 6)  # noqa: E731
            for r in table.itertuples(index=False):
                copy.write_row((run_id, r.model, r.territory, r.bucket, int(r.n), clean(r.mae), clean(r.rmse),
                                clean(r.wape), clean(r.mase), clean(r.bias), clean(r.skill)))
        with conn.cursor().copy(
                """copy mart.forecast_values (forecast_run_id, model_code, territory_code, day, horizon, yhat, yhat_lower,
                   yhat_upper, is_selected) from stdin""") as copy:
            for model_code, by_series in forecasts.items():
                for name, values in by_series.items():
                    chosen = best_by_series.get(name, selected_model) == model_code
                    for h, (day, yhat) in enumerate(zip(future, values), 1):
                        low, high = quantiles.get((model_code, name, bucket_of(h)), (0.0, 0.0))
                        copy.write_row((run_id, model_code, name, day.date(), h, round(float(yhat), 4),
                                        round(max(0.0, float(yhat) + low), 4), round(max(0.0, float(yhat) + high), 4), chosen))
        conn.execute(
            """update meta.forecast_runs set status = 'success', finished_at = now(), last_actual_day = %s,
                      series_count = %s, selected_model = %s, message = %s where id = %s""",
            (last_actual.date(), len(series), selected_model,
             ", ".join(f"{m} WAPE {total.loc[m, 'wape']:.3f}" for m in total.index if np.isfinite(total.loc[m, "wape"])),
             run_id))
    wape = {m: round(float(total.loc[m, "wape"]), 4) for m in total.index if np.isfinite(total.loc[m, "wape"])}
    skill = total.loc[selected_model, "skill"]
    say(f"{target['name']} – выбрана модель {selected_model}, WAPE {wape[selected_model]:.3f} "
        f"({versus(skill, 'наивной')}), все модели " + ", ".join(f"{m} {v:.3f}" for m, v in wape.items()))
    return {"status": "success", "series_count": len(series), "last_actual_day": str(last_actual.date()),
            "selected_model": selected_model, "wape": wape}
