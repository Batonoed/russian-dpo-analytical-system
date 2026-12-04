"""Прогноз суточного числа новых ДПО-вакансий по РФ, округам и крупным субъектам.

Проверка на истории, выбор модели с наименьшим WAPE для каждого ряда, интервалы по квантилям ошибок проверки.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta, timezone

import numpy as np
import pandas as pd
from psycopg.types.json import Jsonb

from dpo_monitor.db.pool import connection
from dpo_monitor.forecast.evaluation import (backtest_origins, bucket_of, metrics, residual_quantiles, run_backtest,
                                             weekly_metrics)
from dpo_monitor.forecast.features import calendar_frame, daily_key_rate
from dpo_monitor.forecast.models import Context, build_models, future_index
from dpo_monitor.settings import get_settings

log = logging.getLogger("dpo_monitor.forecast")
_lock = threading.Lock()


class ForecastAlreadyRunning(Exception):
    pass


def last_complete_day(last_seen) -> pd.Timestamp:
    """Последний полный день публикаций. День полон, если данные получены после 14:00 МСК следующего дня,
    так как часть вакансий появляется в API с опозданием. Та же формула в mart.data_status.
    """
    msk = last_seen.astimezone(timezone.utc) + timedelta(hours=3)
    return pd.Timestamp((msk - timedelta(hours=14)).date()) - pd.Timedelta(days=1)


def _load_series(conn, cfg, last_actual: pd.Timestamp, start: pd.Timestamp) -> dict[str, pd.Series]:
    # Поправка на смещение выжившего для дней до начала ежедневного сбора
    column = "coalesce(new_dpo_vacancies_adj, new_dpo_vacancies)" if cfg.use_adjusted_history else "new_dpo_vacancies"
    rows = conn.execute(
        f"""select day, territory_code, federal_district_code, {column} as value
             from mart.vacancy_daily where day between %s and %s""", (start.date(), last_actual.date())).fetchall()
    index = pd.date_range(start, last_actual, freq="D")
    frame = pd.DataFrame(rows, columns=["day", "territory_code", "federal_district_code", "value"])
    if frame.empty:
        return {}
    frame["day"] = pd.to_datetime(frame["day"])
    frame["value"] = frame["value"].astype(float)

    def to_series(part: pd.DataFrame) -> pd.Series:
        return part.groupby("day")["value"].sum().reindex(index, fill_value=0.0)

    series = {"RU": to_series(frame)}
    for code, part in frame.dropna(subset=["federal_district_code"]).groupby("federal_district_code"):
        series[code] = to_series(part)
    recent_from = last_actual - pd.Timedelta(days=55)
    for code, part in frame.groupby("territory_code"):
        y = to_series(part)
        if y.loc[recent_from:].mean() >= cfg.min_daily_mean:
            series[code] = y
    return series


def run_forecast(trigger_type: str = "manual", user_id: int | None = None, load_run_id: int | None = None,
                 progress=None) -> dict:
    if not _lock.acquire(blocking=False):
        raise ForecastAlreadyRunning()
    started = time.monotonic()
    cfg = get_settings().forecast
    say = progress or (lambda message: log.info(message))
    try:
        with connection("etl") as conn:
            run_id = conn.execute(
                """insert into meta.forecast_runs (trigger_type, requested_by, load_run_id, target, frequency,
                                                   horizon_days, backtest_origins, params)
                   values (%s, %s, %s, 'new_dpo_vacancies', 'day', %s, %s, %s) returning id""",
                (trigger_type, user_id, load_run_id, cfg.horizon_days, cfg.backtest_origins, Jsonb(cfg.model_dump())),
            ).fetchone()["id"]
        try:
            summary = _calculate(run_id, cfg, say)
        except Exception as exc:
            log.exception("Расчёт прогноза #%s завершился ошибкой", run_id)
            with connection("etl") as conn:
                conn.execute("update meta.forecast_runs set status = 'failed', finished_at = now(), message = %s where id = %s",
                             (f"{type(exc).__name__} – {exc}"[:2000], run_id))
            raise
        summary.update(run_id=run_id, duration_sec=round(time.monotonic() - started, 1))
        return summary
    finally:
        _lock.release()


def _finish(run_id: int, status: str, message: str, **fields) -> None:
    with connection("etl") as conn:
        conn.execute(
            """update meta.forecast_runs set status = %s, finished_at = now(), message = %s,
                      last_actual_day = coalesce(%s, last_actual_day), series_count = coalesce(%s, series_count),
                      selected_model = coalesce(%s, selected_model)
                where id = %s""",
            (status, message, fields.get("last_actual_day"), fields.get("series_count"), fields.get("selected_model"), run_id))


def _calculate(run_id: int, cfg, say) -> dict:
    horizon = cfg.horizon_days
    with connection("etl") as conn:
        last_seen = conn.execute("select max(last_seen_at) as t from core.vacancies").fetchone()["t"]
        max_day = conn.execute("select max(day) as d from mart.vacancy_daily").fetchone()["d"]
        if last_seen is None or max_day is None:
            _finish(run_id, "insufficient_data", "Нет данных о вакансиях")
            return {"status": "insufficient_data", "message": "Нет данных о вакансиях"}
        last_actual = min(last_complete_day(last_seen), pd.Timestamp(max_day))
        origins = backtest_origins(last_actual, horizon, cfg.backtest_origins, cfg.origin_step_days)
        max_window = max(cfg.windows.values())
        start = origins[0] - pd.Timedelta(days=max(max_window, cfg.min_history_days) + 28)
        series = _load_series(conn, cfg, last_actual, start)
        first_day = conn.execute("select min(day) as d from mart.vacancy_daily where new_dpo_vacancies > 0").fetchone()["d"]
        calendar_rows = conn.execute("select day, day_type, is_workday from core.calendar_days where day between %s and %s",
                                     (start.date(), (last_actual + pd.Timedelta(days=horizon)).date())).fetchall()
        rate_rows = conn.execute("select day, rate from mart.key_rate_daily where day between %s and %s",
                                 ((start - pd.Timedelta(days=40)).date(), last_actual.date())).fetchall()

    history_days = (origins[0] - pd.Timestamp(first_day)).days if first_day else 0
    if not series or history_days < cfg.min_history_days:
        message = (f"Недостаточно истории, до первой точки отсчёта проверки {history_days} дн., нужно не меньше "
                   f"{cfg.min_history_days} (последний фактический день {last_actual.date()})")
        _finish(run_id, "insufficient_data", message, last_actual_day=last_actual.date())
        say(message)
        return {"status": "insufficient_data", "message": message}

    context = Context(calendar=calendar_frame(calendar_rows, start.date(), (last_actual + pd.Timedelta(days=horizon)).date()),
                      key_rate=daily_key_rate(rate_rows, start.date(), (last_actual + pd.Timedelta(days=horizon)).date()))
    models = build_models(cfg.windows, cfg.gbm_target_cap)
    say(f"Рядов {len(series)} (РФ, округа, субъекты ≥ {cfg.min_daily_mean:g} в день), последний фактический день "
        f"{last_actual.date()}, точек отсчёта {len(origins)}, горизонт {horizon} дн.")

    backtest = run_backtest(models, series, origins, horizon, context, log=say)
    table = metrics(backtest, series, origins[0])
    per_series = table[(table["bucket"] == "all") & (table["territory"] != "ALL")]
    best_by_series = (per_series.dropna(subset=["wape"]).sort_values("wape")
                      .drop_duplicates("territory").set_index("territory")["model"].to_dict())
    total = table[(table["bucket"] == "all") & (table["territory"] == "ALL")].set_index("model")
    if total["wape"].dropna().empty:
        message = "На периоде проверки нет ни одной ДПО-вакансии, качество моделей оценить нельзя"
        _finish(run_id, "insufficient_data", message, last_actual_day=last_actual.date(), series_count=len(series))
        say(message)
        return {"status": "insufficient_data", "message": message}
    selected_model = total["wape"].dropna().idxmin()
    # Недельные суммы – единица, в которой аналитик читает прогноз
    weekly = weekly_metrics(backtest)
    quantiles = residual_quantiles(backtest, cfg.interval_coverage)

    say("Финальное обучение на всей истории")
    future = future_index(last_actual, horizon)
    forecasts = {model.code: model.predict(series, last_actual, horizon, context) for model in models}

    with connection("etl") as conn:
        with conn.cursor().copy(
                "copy mart.forecast_backtest (forecast_run_id, model_code, territory_code, origin_day, horizon, day, actual, yhat) from stdin") as copy:
            for r in backtest.itertuples(index=False):
                if np.isfinite(r.actual):
                    copy.write_row((run_id, r.model, r.series, r.origin.date(), r.horizon, r.day.date(),
                                    round(r.actual, 4), round(r.yhat, 4)))
        with conn.cursor().copy(
                """copy mart.forecast_metrics (forecast_run_id, model_code, territory_code, horizon_bucket, n, mae, rmse, wape,
                   mase, bias, skill_vs_baseline) from stdin""") as copy:
            clean = lambda v: None if v is None or not np.isfinite(v) else round(float(v), 6)  # noqa: E731
            for r in table.itertuples(index=False):
                copy.write_row((run_id, r.model, r.territory, r.bucket, int(r.n), clean(r.mae), clean(r.rmse),
                                clean(r.wape), clean(r.mase), clean(r.bias), clean(r.skill)))
            for r in weekly.itertuples(index=False):
                copy.write_row((run_id, r.model, r.territory, "week", int(r.n), clean(r.mae), clean(r.rmse),
                                clean(r.wape), None, clean(r.bias), clean(r.skill)))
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
            """update meta.forecast_runs set status = 'success', finished_at = now(), last_actual_day = %s, series_count = %s,
                      selected_model = %s, message = %s where id = %s""",
            (last_actual.date(), len(series), selected_model,
             ", ".join(f"{m} WAPE {total.loc[m, 'wape']:.3f}" for m in total.index if np.isfinite(total.loc[m, "wape"])), run_id))

    wape = {m: round(float(total.loc[m, "wape"]), 4) for m in total.index if np.isfinite(total.loc[m, "wape"])}
    week_total = weekly[weekly["territory"] == "ALL"].set_index("model")
    say(f"Прогноз рассчитан, выбрана модель {selected_model} (против базовой {total.loc[selected_model, 'skill']:+.1%}). "
        f"WAPE по всем рядам " + ", ".join(f"{m} {v:.3f}" for m, v in wape.items()) +
        f". WAPE недельных сумм {week_total.loc[selected_model, 'wape']:.3f} "
        f"({week_total.loc[selected_model, 'skill']:+.1%} против базовой)")
    return {"status": "success", "series_count": len(series), "last_actual_day": str(last_actual.date()),
            "selected_model": selected_model, "wape": wape}
