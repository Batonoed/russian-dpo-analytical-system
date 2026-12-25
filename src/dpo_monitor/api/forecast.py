"""API прогноза. Запуск расчёта (инженер), результаты и метрики (аналитик, инженер)."""
from __future__ import annotations

import logging
import threading
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.db.pool import connection
from dpo_monitor.forecast import service

router = APIRouter(prefix="/api/forecast", tags=["forecast"])
engineer = require_role("engineer")
readers = require_role("analyst", "engineer")
log = logging.getLogger(__name__)

VACANCIES = "new_dpo_vacancies"

RUN_COLUMNS = """r.id, r.status, r.trigger_type, u.login as requested_by, r.load_run_id, r.started_at, r.finished_at,
                 extract(epoch from (coalesce(r.finished_at, now()) - r.started_at))::float8 as duration_sec,
                 r.target, r.frequency, r.horizon_days, r.backtest_origins, r.last_actual_day, r.series_count,
                 r.selected_model, m.name as selected_model_name, r.message"""


def _targets(conn) -> list[dict]:
    return conn.execute(
        "select code, name, unit, frequency, source from mart.forecast_targets order by sort_order, name").fetchall()


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
def start_forecast(request: Request, target: str = Query(VACANCIES), user: CurrentUser = Depends(engineer)) -> dict:
    if service._lock.locked():
        raise HTTPException(status.HTTP_409_CONFLICT, "Прогноз уже рассчитывается")
    with connection(user.role) as conn:
        if target not in {t["code"] for t in _targets(conn)}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Неизвестный показатель прогноза")

    def worker() -> None:
        try:
            if target == VACANCIES:
                service.run_forecast("manual", user_id=user.id)
            else:
                from dpo_monitor.forecast.labour import run_labour_forecast

                run_labour_forecast("manual", user_id=user.id)
        except service.ForecastAlreadyRunning:
            pass
        except Exception:  # noqa: BLE001 – ошибка записана в meta.forecast_runs
            log.exception("Ручной расчёт прогноза завершился ошибкой")

    threading.Thread(target=worker, name="forecast", daemon=True).start()
    with connection("auth") as conn:
        audit(conn, request, user, "forecast.started", "forecast_run", None, {"target": target})
    return {"ok": True}


@router.get("/runs")
def forecast_runs(limit: int = Query(20, ge=1, le=100), target: str | None = None,
                  user: CurrentUser = Depends(readers)) -> list[dict]:
    with connection(user.role) as conn:
        users_join = "left join app.users u on u.id = r.requested_by" if user.role == "engineer" else \
                     "left join (select null::bigint as id, null::text as login) u on false"
        return conn.execute(
            f"""select {RUN_COLUMNS} from meta.forecast_runs r {users_join}
                 left join meta.forecast_models m on m.code = r.selected_model
                 where %s::text is null or r.target = %s
                 order by r.id desc limit %s""", (target, target, limit)).fetchall()


def _actual_vacancies(conn, territory: str, run: dict, since: date) -> list[dict]:
    if territory == "RU":
        where, args = "", ()
    elif territory.startswith("FD-"):
        where, args = "federal_district_code = %s and", (territory,)
    else:
        where, args = "territory_code = %s and", (territory,)
    # Факт с той же поправкой, что у обучающего ряда, и наблюдавшийся рядом
    return conn.execute(
        f"""select day, round(sum(coalesce(new_dpo_vacancies_adj, new_dpo_vacancies)))::int as value,
                   sum(new_dpo_vacancies)::int as observed
              from mart.vacancy_daily
             where {where} day between %s and %s group by day order by day""",
        (*args, since, run["last_actual_day"])).fetchall()


@router.get("/latest")
def latest(target: str = VACANCIES, territory: str = "RU", history_days: int | None = Query(None, ge=14, le=4000),
           user: CurrentUser = Depends(readers)) -> dict:
    with connection(user.role) as conn:
        targets = _targets(conn)
        current_target = next((t for t in targets if t["code"] == target), None)
        if current_target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Неизвестный показатель прогноза")
        run = conn.execute(
            """select r.id, r.finished_at, r.target, r.frequency, r.horizon_days, r.backtest_origins, r.last_actual_day,
                      r.series_count, r.selected_model, r.params, r.message
                 from meta.forecast_runs r where r.status = 'success' and r.target = %s
                order by r.id desc limit 1""", (target,)).fetchone()
        models = conn.execute("select code, name, role, description from meta.forecast_models order by role, code").fetchall()
        # Сбои расчёта аналитику не показываются, они в журнале расчётов инженера
        last_attempt = conn.execute(
            """select status, finished_at, message from meta.forecast_runs
                where target = %s and status = 'insufficient_data' order by id desc limit 1""",
            (target,)).fetchone()
        if not run:
            return {"run": None, "last_attempt": last_attempt, "models": models, "targets": targets,
                    "target": current_target, "territories": []}

        territories = conn.execute(
            """select code, name, kind from (
                   select distinct v.territory_code as code, coalesce(t.name, v.territory_code) as name,
                          coalesce(t.kind, 'country') as kind
                     from mart.forecast_values v left join mart.dim_territory t on t.code = v.territory_code
                    where v.forecast_run_id = %s) x
                order by case kind when 'country' then 0 when 'federal_district' then 1 else 2 end, name""",
            (run["id"],)).fetchall()
        if territory not in {t["code"] for t in territories}:
            territory = "RU" if any(t["code"] == "RU" for t in territories) else territories[0]["code"]

        backtest = conn.execute(
            """select model_code, origin_day, day, actual, yhat from mart.forecast_backtest
                where forecast_run_id = %s and territory_code = %s order by model_code, origin_day, day""",
            (run["id"], territory)).fetchall()
        # История для графика (3 года или 12 недель) и запас перед первой точкой проверки (2 года или 6 недель)
        history, before = (1100, 740) if run["frequency"] == "month" else (83, 42)
        first_origin = min((b["origin_day"] for b in backtest), default=run["last_actual_day"])
        since = min(run["last_actual_day"] - timedelta(days=history_days or history), first_origin - timedelta(days=before))
        state = conn.execute("select collection_start_day from mart.data_status").fetchone()
        if run["frequency"] == "month":
            actual = conn.execute(
                """select period as day, value::float8 as value from mart.labour_monthly
                    where indicator_code = %s and territory_code = %s and period >= %s order by period""",
                (target, territory, since)).fetchall()
        else:
            actual = _actual_vacancies(conn, territory, run, since)

        values = conn.execute(
            """select model_code, day, horizon, yhat, yhat_lower, yhat_upper, is_selected from mart.forecast_values
                where forecast_run_id = %s and territory_code = %s order by model_code, day""",
            (run["id"], territory)).fetchall()
        metrics = conn.execute(
            """select model_code, territory_code, horizon_bucket, n, mae, rmse, wape, mase, bias, skill_vs_baseline
                 from mart.forecast_metrics where forecast_run_id = %s and territory_code in (%s, 'ALL')
                order by territory_code, model_code, horizon_bucket""", (run["id"], territory)).fetchall()
        # Фактическое покрытие интервала: доля дней последних 90, попавших в интервал прогноза, сделанного до них
        interval_check = None
        if run["frequency"] == "day":
            interval_check = conn.execute(
                """select count(*) as days, count(direction) as outside,
                          round(1 - count(direction)::numeric / nullif(count(*), 0), 3)::float8 as coverage
                     from mart.demand_anomalies where territory_code = %s""", (territory,)).fetchone()
    selected = next((v["model_code"] for v in values if v["is_selected"]), run["selected_model"])
    baseline = "naive" if run["frequency"] == "month" else "seasonal_naive"
    return {"run": run, "last_attempt": last_attempt, "models": models, "targets": targets, "target": current_target,
            "collection_start_day": state["collection_start_day"] if state else None,
            "baseline_model": baseline, "territories": territories, "territory": territory,
            "selected_model": selected, "actual": actual, "forecast": values, "metrics": metrics, "backtest": backtest,
            "interval_check": interval_check}
