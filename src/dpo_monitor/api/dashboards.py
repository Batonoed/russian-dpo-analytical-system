"""API дашбордов. Предметный (аналитик), операционный (инженер), происхождение показателей.
Дашборды читают только витрины и журналы.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response

from dpo_monitor import paths, reports
from dpo_monitor.api.deps import CurrentUser, require_role
from dpo_monitor.api.etl import run_title
from dpo_monitor.db.pool import connection
from dpo_monitor.etl import service
from dpo_monitor.etl.vacancy_rules import RULES_QUALITY, RULES_VERSION
from dpo_monitor.etl.runner import INTERRUPTED
from dpo_monitor.settings import get_settings

router = APIRouter(prefix="/api/dashboards", tags=["dashboards"])

# Оценка числа строк. У таблицы, которую PostgreSQL ещё не анализировал, reltuples = -1 – числа нет, а не ноль
ROWS_ESTIMATE = "case when c.reltuples >= 0 then c.reltuples::bigint end"
analyst = require_role("analyst")
engineer = require_role("engineer")
lineage_readers = require_role("analyst", "engineer")

# Норма свежести в часах, если её нет в правилах актуальности
FRESHNESS_NORM_HOURS = {"trudvsem_vacancies": 36, "cbr_key_rate": 96, "prod_calendar": 24 * 35, "minobr_1pk": 24 * 400}
KIND_ORDER = "case kind when 'country' then 0 when 'federal_district' then 1 else 2 end"


def _msk_today():
    return (datetime.now(timezone.utc) + timedelta(hours=3)).date()


def _num(value):
    return None if value is None else float(value)


def _territory_where(territory: dict) -> tuple[str, tuple]:
    if territory["kind"] == "country":
        return "true", ()
    if territory["kind"] == "federal_district":
        return "federal_district_code = %s", (territory["code"],)
    return "territory_code = %s", (territory["code"],)


def _add_places(rows: list[dict], key: str) -> None:
    """Место по показателю, первое у самого высокого значения. Территории без вакансий в счёт не идут."""
    counted = [r for r in rows if r["vacancies_28d"] and r[key] is not None]
    for r in rows:
        r[f"{key}_rank"], r[f"{key}_of"] = None, len(counted)
    for r in counted:
        r[f"{key}_rank"] = 1 + sum(other[key] > r[key] for other in counted)


def _rating(conn, last_day, section: int | None) -> tuple[list[dict], list[dict]]:
    """Субъекты и округа, ДПО-вакансии за 28 дней и обеспеченность обучением."""
    rows = conn.execute(
        """with cur as (select territory_code, sum(new_dpo_vacancies) as dpo, sum(new_vacancies) as vac
                          from mart.vacancy_daily where day between %(last)s::date - 27 and %(last)s group by 1),
                prev as (select territory_code, sum(new_dpo_vacancies) as dpo
                           from mart.vacancy_daily where day between %(last)s::date - 55 and %(last)s::date - 28 group by 1)
           select t.code, t.name, t.kind, t.federal_district_code, t.federal_district_name,
                  coalesce(c.dpo, 0)::int as dpo_28d, coalesce(c.vac, 0)::int as vacancies_28d, coalesce(p.dpo, 0)::int as dpo_prev_28d,
                  i.mismatch_index::float8 as mismatch_index, i.dpo_vacancies_total, i.trained_total::float8 as trained_total,
                  o.okved_section as top_deficit_section, o.name as top_deficit_name,
                  g.log2_ratio::float8 as coverage_log2, g.trained_per_vacancy::float8 as trained_per_vacancy,
                  g.dpo_vacancies as coverage_vacancies, g.rank_in_section, g.regions_in_section,
                  (g.territory_code is not null and g.trained = 0) as coverage_zero,
                  j.log2_ratio::float8 as adj_log2, j.std_error::float8 as adj_error, (j.territory_code is not null and j.trained_avg = 0) as adj_zero,
                  j.log2_low::float8 as adj_low, j.log2_high::float8 as adj_high,
                  j.p_value < 0.05 as adj_significant, j.check_log2::float8 as adj_check,
                  j.rank_in_section as adj_rank, j.regions_in_section as adj_regions
             from mart.dim_territory t
             left join cur c on c.territory_code = t.code
             left join prev p on p.territory_code = t.code
             left join mart.alignment_index i on i.territory_code = t.code
             left join mart.dim_okved o on o.row_no = i.top_deficit_okved
             left join mart.training_coverage g on g.territory_code = t.code and g.okved_row_no = %(section)s
             left join mart.training_coverage_adj j on j.territory_code = t.code and j.okved_row_no = %(section)s
            where t.kind in ('region', 'federal_district')
            order by t.name""", {"last": last_day, "section": section}).fetchall()
    regions = [r for r in rows if r["kind"] == "region"]
    districts = {r["code"]: r for r in rows if r["kind"] == "federal_district"}
    for d in districts.values():
        members = [r for r in regions if r["federal_district_code"] == d["code"]]
        d["dpo_28d"] = sum(r["dpo_28d"] for r in members)
        d["vacancies_28d"] = sum(r["vacancies_28d"] for r in members)
        d["dpo_prev_28d"] = sum(r["dpo_prev_28d"] for r in members)
        d["regions"] = len(members)
    total = sum(r["dpo_28d"] for r in regions) or None
    for r in rows:
        r["share_of_ru"] = r["dpo_28d"] / total if total else None
        r["dpo_share"] = r["dpo_28d"] / r["vacancies_28d"] if r["vacancies_28d"] else None
    for group in (regions, list(districts.values())):
        for key in ("dpo_28d", "dpo_share", "trained_total"):
            _add_places(group, key)
    return regions, list(districts.values())


def _coverage_sections(conn, section: int | None) -> tuple[list[dict], int | None, dict | None]:
    """Разделы с рассчитанной обеспеченностью, выбранный раздел и сведения о показателе с поправкой."""
    sections = conn.execute(
        """select g.okved_row_no, o.okved_section, o.name, count(*) filter (where g.kind = 'region') as regions,
                  sum(g.dpo_vacancies) filter (where g.kind = 'region') as dpo_vacancies
             from mart.training_coverage g join mart.dim_okved o on o.row_no = g.okved_row_no
            group by 1, 2, 3 having count(*) filter (where g.kind = 'region') > 0
            order by dpo_vacancies desc""").fetchall()
    if section is None or section not in {s["okved_row_no"] for s in sections}:
        section = sections[0]["okved_row_no"] if sections else None
    adjusted = conn.execute(
        """select min(training_from) as training_from, max(training_to) as training_to,
                  min(demand_from) as demand_from, max(demand_to) as demand_to, count(*) as cells
             from mart.training_coverage_adj""").fetchone()
    if not adjusted["cells"]:
        return sections, section, None
    # Субъекты выбранного раздела, чьё отличие от типичного не объясняется погрешностью
    significant = conn.execute(
        """select count(*) as regions, count(*) filter (where p_value < 0.05 and log2_ratio < 0) as below,
                  count(*) filter (where p_value < 0.05 and log2_ratio > 0) as above,
                  count(*) filter (where p_adjusted < 0.05) as confirmed
             from mart.training_coverage_adj where okved_row_no = %s""", (section,)).fetchone()
    # Согласие рангов с расчётом по вакансиям за год в выбранном разделе
    check = conn.execute(
        """with r as (select check_from, check_to, rank() over (order by log2_ratio) as x, rank() over (order by check_log2) as y
                        from mart.training_coverage_adj where okved_row_no = %s and check_log2 is not null)
           select min(check_from) as check_from, max(check_to) as check_to, count(*) as regions, corr(x, y)::float8 as rank_corr
             from r""", (section,)).fetchone()
    return sections, section, {**adjusted, "significant": significant if significant["regions"] else None,
                               "check": check if check["regions"] else None}


TOP_PROFESSIONS = 15


def _breakdown(conn, where: str, args: tuple, last_day, days: int) -> dict:
    """Спрос за последние days дней по видам требований и профессиям."""
    first = last_day - timedelta(days=days - 1)
    totals = conn.execute(
        f"""select coalesce(sum(new_vacancies), 0)::int as vacancies, coalesce(sum(new_dpo_vacancies), 0)::int as dpo,
                   coalesce(sum(new_training_vacancies), 0)::int as training
              from mart.vacancy_daily where day between %s and %s and {where}""", (first, last_day, *args)).fetchone()
    counts = {r["requirement"]: r["vacancies"] for r in conn.execute(
        f"""select requirement, sum(vacancies)::int as vacancies from mart.demand_requirements
             where day between %s and %s and {where} group by 1""", (first, last_day, *args)).fetchall()}
    requirements = [dict(r, vacancies=counts.get(r["code"], 0)) for r in conn.execute(
        "select code, feature, name from mart.dim_requirement order by sort_order").fetchall()]
    rows = conn.execute(
        f"""select feature, profession, sum(vacancies)::int as vacancies from mart.demand_professions
             where day between %s and %s and {where} group by 1, 2 order by 3 desc, 2""", (first, last_day, *args)).fetchall()
    professions = {}
    for feature in ("dpo", "training"):
        items = [r for r in rows if r["feature"] == feature]
        top = items[:TOP_PROFESSIONS]
        professions[feature] = {"top": [{"profession": r["profession"], "vacancies": r["vacancies"]} for r in top],
                                "other": sum(r["vacancies"] for r in items[TOP_PROFESSIONS:]), "distinct": len(items)}
    return {"days": days, "from": first, "to": last_day, "totals": totals, "requirements": requirements,
            "professions": professions}


@router.get("/map")
def region_map(section: int | None = Query(None, ge=2, le=22), user: CurrentUser = Depends(analyst)) -> dict:
    """Показатели субъектов для карты, те же, что в рейтинге предметного дашборда."""
    with connection(user.role) as conn:
        state = conn.execute("select * from mart.data_status").fetchone()
        if not state or state["vacancies_last_complete_day"] is None:
            return {"ready": False, "state": state}
        sections, section, adjusted = _coverage_sections(conn, section)
        regions, _ = _rating(conn, state["vacancies_last_complete_day"], section)
    return {"ready": True, "state": state, "sections": sections, "section": section, "adjusted": adjusted, "regions": regions}


COMPARE_MAX = 4          # больше четырёх линий на графике не различить
COMPARE_MIN_DPO = 30     # ДПО-вакансий за период, с которых доли субъекта входят в типичные


def _typical(values) -> float | None:
    """Медиана известных значений: показатель типичного субъекта."""
    known = [v for v in values if v is not None]
    return median(known) if known else None


@router.get("/compare")
def compare(codes: list[str] = Query(default=[], max_length=COMPARE_MAX), section: int | None = Query(None, ge=2, le=22),
            weeks: int = Query(26, ge=8, le=52), days: int = Query(90, ge=28, le=365),
            user: CurrentUser = Depends(analyst)) -> dict:
    """Субъекты рядом друг с другом и с типичным субъектом. Без codes – три субъекта с наибольшим спросом."""
    with connection(user.role) as conn:
        state = conn.execute("select * from mart.data_status").fetchone()
        if not state or state["vacancies_last_complete_day"] is None:
            return {"ready": False, "state": state}
        last = state["vacancies_last_complete_day"]
        sections, section, adjusted = _coverage_sections(conn, section)
        regions, _ = _rating(conn, last, section)
        by_code = {r["code"]: r for r in regions}
        chosen = list(dict.fromkeys(c for c in codes if c in by_code))
        if not chosen:
            chosen = [r["code"] for r in sorted(regions, key=lambda r: -r["dpo_28d"])[:3]]
        labour = {r["territory_code"]: r for r in conn.execute(
            """select territory_code, period, value::float8 as value from mart.labour_monthly
                where indicator_code = 'unemployment_rate_3m' and kind = 'region'
                  and period = (select max(period) from mart.labour_monthly
                                 where indicator_code = 'unemployment_rate_3m' and kind = 'region')""").fetchall()}
        first_week, first_day = last - timedelta(days=7 * weeks - 1), last - timedelta(days=days - 1)
        weekly = conn.execute(
            """select territory_code, (day - %s::date) / 7 as week, sum(new_vacancies)::int as vacancies,
                      sum(new_dpo_vacancies)::int as dpo
                 from mart.vacancy_daily where day between %s and %s group by 1, 2""", (first_week, first_week, last)).fetchall()
        demand = conn.execute(
            """select territory_code, requirement, sum(vacancies)::int as vacancies from mart.demand_requirements
                where feature = 'dpo' and day between %s and %s group by 1, 2""", (first_day, last)).fetchall()
        totals = {r["territory_code"]: r["dpo"] for r in conn.execute(
            """select territory_code, sum(new_dpo_vacancies)::int as dpo from mart.vacancy_daily
                where day between %s and %s group by 1""", (first_day, last)).fetchall()}
        requirements = conn.execute(
            "select code, name from mart.dim_requirement where feature = 'dpo' order by sort_order").fetchall()
        professions = conn.execute(
            """select territory_code, profession, vacancies from (
                      select territory_code, profession, sum(vacancies)::int as vacancies,
                             row_number() over (partition by territory_code order by sum(vacancies) desc, profession) as n
                        from mart.demand_professions
                       where feature = 'dpo' and territory_code = any(%s) and day between %s and %s group by 1, 2) x
                where n <= 5 order by territory_code, n""", (chosen, first_day, last)).fetchall()

    shares: dict = defaultdict(dict)       # субъект → неделя → доля ДПО
    for r in weekly:
        if r["vacancies"]:
            shares[r["territory_code"]][r["week"]] = r["dpo"] / r["vacancies"]
    structure: dict = defaultdict(dict)    # субъект → вид требования → доля среди ДПО-вакансий
    for r in demand:
        if totals.get(r["territory_code"]):
            structure[r["territory_code"]][r["requirement"]] = r["vacancies"] / totals[r["territory_code"]]
    enough = [code for code in by_code if (totals.get(code) or 0) >= COMPARE_MIN_DPO]

    def unemployment(code: str) -> float | None:
        return labour[code]["value"] if code in labour else None

    items = [{**by_code[code], "unemployment": unemployment(code), "dpo_period": totals.get(code) or 0,
              "weekly": [shares[code].get(w) for w in range(weeks)],
              "requirements": {r["code"]: structure[code].get(r["code"], 0.0) for r in requirements} if totals.get(code) else None,
              "professions": [{"profession": p["profession"], "vacancies": p["vacancies"], "share": p["vacancies"] / totals[code]}
                              for p in professions if p["territory_code"] == code]} for code in chosen]
    active = [r for r in regions if r["vacancies_28d"]]  # без территорий, где вакансий не публиковали
    typical = {"dpo_28d": _typical(r["dpo_28d"] for r in active), "vacancies_28d": _typical(r["vacancies_28d"] for r in active),
               "dpo_share": _typical(r["dpo_share"] for r in active), "trained_total": _typical(r["trained_total"] for r in active),
               "unemployment": _typical(unemployment(code) for code in by_code),
               "weekly": [_typical(shares[code].get(w) for code in by_code) for w in range(weeks)],
               "requirements": {r["code"]: _typical(structure[code].get(r["code"], 0.0) for code in enough) for r in requirements}}
    return {"ready": True, "state": state, "sections": sections, "section": section, "adjusted": adjusted,
            "territories": [{"code": r["code"], "name": r["name"]} for r in regions], "codes": chosen, "items": items,
            "typical": typical, "requirements": requirements, "days": days,
            "weeks": [first_week + timedelta(days=7 * w) for w in range(weeks)],
            "labour_period": next(iter(labour.values()))["period"] if labour else None}


@router.get("/subject")
def subject(territory: str = "RU", weeks: int = Query(26, ge=8, le=104), section: int | None = Query(None, ge=2, le=22),
            breakdown_days: int = Query(90, ge=7, le=365), user: CurrentUser = Depends(analyst)) -> dict:
    with connection(user.role) as conn:
        territories = conn.execute(
            f"""select code, name, kind, federal_district_code from mart.dim_territory
                 where kind in ('country', 'federal_district', 'region') order by {KIND_ORDER}, name""").fetchall()
        current = next((t for t in territories if t["code"] == territory), None)
        if current is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Территория не найдена")
        state = conn.execute("select * from mart.data_status").fetchone()
        if not state or state["vacancies_last_complete_day"] is None:
            return {"ready": False, "territories": territories, "territory": current, "state": state}

        last = state["vacancies_last_complete_day"]
        first = last - timedelta(days=7 * weeks - 1)
        where, args = _territory_where(current)
        # Недели заканчиваются последним полным днём
        by_week = {r["week_start"]: r for r in conn.execute(
            f"""select %s::date - ((%s::date - day) / 7) * 7 - 6 as week_start,
                       sum(new_vacancies)::int as vacancies, sum(new_dpo_vacancies)::int as dpo_vacancies,
                       sum(new_training_vacancies)::int as training_vacancies, sum(new_dpo_reposts)::int as dpo_reposts
                  from mart.vacancy_daily where day between %s and %s and {where} group by 1""",
            (last, last, first, last, *args)).fetchall()}
        weekly = []
        for i in range(weeks):
            start = first + timedelta(days=7 * i)
            row = by_week.get(start, {})
            vac, dpo, training = row.get("vacancies", 0), row.get("dpo_vacancies", 0), row.get("training_vacancies", 0)
            weekly.append({"week_start": start, "week_end": start + timedelta(days=6), "vacancies": vac, "dpo_vacancies": dpo,
                           "dpo_reposts": row.get("dpo_reposts", 0),
                           "training_vacancies": training, "dpo_share": dpo / vac if vac else None,
                           "training_share": training / vac if vac else None})

        forecast = None
        run = conn.execute(
            """select r.id, r.finished_at, r.last_actual_day, r.horizon_days
                 from meta.forecast_runs r where r.status = 'success' and r.target = 'new_dpo_vacancies'
                order by r.id desc limit 1""").fetchone()
        if run:
            values = conn.execute(
                """select v.day, v.yhat::float8 as yhat, v.yhat_lower::float8 as yhat_lower, v.yhat_upper::float8 as yhat_upper,
                          v.model_code, m.name as model_name
                     from mart.forecast_values v join meta.forecast_models m on m.code = v.model_code
                    where v.forecast_run_id = %s and v.territory_code = %s and v.is_selected order by v.day""",
                (run["id"], territory)).fetchall()
            if values:
                model = values[0]["model_code"]
                metrics = {r["horizon_bucket"]: r for r in conn.execute(
                    """select horizon_bucket, wape, skill_vs_baseline from mart.forecast_metrics
                        where forecast_run_id = %s and territory_code = %s and model_code = %s""",
                    (run["id"], territory, model)).fetchall()}
                quality = {k: _num(r["wape"]) for k, r in metrics.items()}
                week = metrics.get("week")
                weeks_ahead = []
                for k in range(0, len(values), 7):
                    chunk = values[k:k + 7]
                    if len(chunk) == 7:
                        weeks_ahead.append({"week_start": chunk[0]["day"], "week_end": chunk[-1]["day"],
                                            "dpo_vacancies": sum(v["yhat"] for v in chunk)})
                forecast = {"run_id": run["id"], "finished_at": run["finished_at"], "last_actual_day": run["last_actual_day"],
                            "model_code": model, "model_name": values[0]["model_name"],
                            "next_7": sum(v["yhat"] for v in values[:7]), "next_28": sum(v["yhat"] for v in values[:28]),
                            "wape_1_7": quality.get("1-7"), "wape_all": quality.get("all"), "weeks": weeks_ahead,
                            "wape_week": _num(week["wape"]) if week else None,
                            "skill_week": _num(week["skill_vs_baseline"]) if week else None}

        alignment = conn.execute(
            """select a.okved_row_no, o.okved_section, o.name, a.trained::float8 as trained, a.training_share::float8 as training_share,
                      a.dpo_vacancies, a.demand_share::float8 as demand_share, a.gap::float8 as gap
                 from mart.alignment_okved a join mart.dim_okved o on o.row_no = a.okved_row_no
                where a.territory_code = %s order by a.okved_row_no""", (territory,)).fetchall()
        index = conn.execute(
            """select i.mismatch_index::float8 as mismatch_index, i.dpo_vacancies_total, i.trained_total::float8 as trained_total,
                      i.training_year, i.demand_from, i.demand_to, o.okved_section as top_deficit_section, o.name as top_deficit_name
                 from mart.alignment_index i left join mart.dim_okved o on o.row_no = i.top_deficit_okved
                where i.territory_code = %s""", (territory,)).fetchone()
        coverage = conn.execute(
            """select g.okved_row_no, o.okved_section, o.name, g.trained::float8 as trained, g.dpo_vacancies,
                      g.trained_per_vacancy::float8 as trained_per_vacancy, g.base_per_vacancy::float8 as base_per_vacancy,
                      g.log2_ratio::float8 as log2_ratio, g.rank_in_section, g.regions_in_section,
                      j.log2_ratio::float8 as adj_log2, j.std_error::float8 as adj_error, j.trained_avg::float8 as adj_trained,
                      j.log2_low::float8 as adj_low, j.log2_high::float8 as adj_high,
                      j.p_value < 0.05 as adj_significant, j.check_log2::float8 as adj_check,
                      j.demand_estimate::float8 as adj_demand, j.vacant_jobs::float8 as adj_vacant_jobs,
                      j.rank_in_section as adj_rank, j.regions_in_section as adj_regions
                 from mart.training_coverage g join mart.dim_okved o on o.row_no = g.okved_row_no
                 left join mart.training_coverage_adj j using (territory_code, okved_row_no)
                where g.territory_code = %s order by g.dpo_vacancies desc""", (territory,)).fetchall()
        sections, section, adjusted = _coverage_sections(conn, section)
        regions, districts = _rating(conn, last, section)
        breakdown = _breakdown(conn, where, args, last, breakdown_days)
        labour = conn.execute(
            """select l.indicator_code, l.indicator_name, l.unit, l.period, l.value::float8 as value,
                      lag(l.value) over (partition by l.indicator_code order by l.period)::float8 as previous
                 from mart.labour_monthly l where l.territory_code = %s and l.indicator_code = 'unemployment_rate_3m'
                order by l.period desc limit 2""", (territory,)).fetchall()
        labour_forecast = conn.execute(
            """select v.day, v.yhat::float8 as yhat, m.name as model_name, r.last_actual_day
                 from mart.forecast_values v
                 join meta.forecast_runs r on r.id = v.forecast_run_id
                 join meta.forecast_models m on m.code = v.model_code
                where r.status = 'success' and r.target = 'unemployment_rate_3m' and v.is_selected
                  and v.territory_code = %s
                  and r.id = (select max(id) from meta.forecast_runs where status = 'success' and target = 'unemployment_rate_3m')
                order by v.day desc limit 1""", (territory,)).fetchone()
        premium = conn.execute(
            """select profession, vacancies_dpo, vacancies_base, median_dpo::float8 as median_dpo,
                      median_base::float8 as median_base, premium::float8 as premium, days
                 from mart.salary_premium where territory_code = %s order by premium desc, vacancies_dpo desc""",
            (territory,)).fetchall()
        anomaly_rows = conn.execute(
            """select day, actual::float8 as actual, yhat::float8 as yhat, yhat_lower::float8 as yhat_lower,
                      yhat_upper::float8 as yhat_upper, deviation::float8 as deviation, direction
                 from mart.demand_anomalies where territory_code = %s and day >= %s and is_workday order by day desc""",
            (territory, last - timedelta(days=27))).fetchall()
        refreshed = conn.execute("select max(finished_at) as t from meta.mart_refreshes").fetchone()["t"]

    cur, prev = weekly[-1], weekly[-2]
    peers = regions if current["kind"] == "region" else districts if current["kind"] == "federal_district" else []
    own = next((r for r in peers if r["code"] == current["code"]), None)
    if own is None:  # РФ – сумма субъектов
        own = {"dpo_28d": sum(r["dpo_28d"] for r in regions), "dpo_prev_28d": sum(r["dpo_prev_28d"] for r in regions)}
    kpi = {"week_start": cur["week_start"], "week_end": cur["week_end"],
           "vacancies_week": cur["vacancies"], "vacancies_prev_week": prev["vacancies"],
           "vacancies_week_change": (cur["vacancies"] - prev["vacancies"]) / prev["vacancies"] if prev["vacancies"] else None,
           "dpo_28d": own["dpo_28d"], "dpo_prev_28d": own["dpo_prev_28d"],
           "dpo_28d_change": (own["dpo_28d"] - own["dpo_prev_28d"]) / own["dpo_prev_28d"] if own["dpo_prev_28d"] else None,
           "dpo_28d_rank": own.get("dpo_28d_rank"), "dpo_28d_peers": own.get("dpo_28d_of"),
           "dpo_week": cur["dpo_vacancies"], "dpo_prev_week": prev["dpo_vacancies"], "dpo_week_reposts": cur["dpo_reposts"],
           "dpo_week_change": (cur["dpo_vacancies"] - prev["dpo_vacancies"]) / prev["dpo_vacancies"] if prev["dpo_vacancies"] else None,
           "dpo_share_week": cur["dpo_share"], "dpo_share_prev_week": prev["dpo_share"],
           "training_week": cur["training_vacancies"], "training_prev_week": prev["training_vacancies"],
           "training_share_week": cur["training_share"]}
    anomalies = {"checked_days": len(anomaly_rows),
                 "items": [r for r in anomaly_rows if r["direction"]],
                 "last_day": anomaly_rows[0]["day"] if anomaly_rows else None}
    return {"ready": True, "territories": territories, "territory": current, "state": state, "refreshed_at": refreshed,
            "lag_days": (_msk_today() - last).days, "rules_quality": RULES_QUALITY if RULES_QUALITY["version"] == RULES_VERSION else None,
            "kpi": kpi, "weekly": weekly, "forecast": forecast, "alignment": alignment, "index": index,
            "coverage": coverage, "adjusted": adjusted, "sections": sections, "section": section, "breakdown": breakdown,
            "regions": regions, "districts": districts, "premium": premium, "anomalies": anomalies,
            "labour": {"latest": labour[0] if labour else None, "forecast": labour_forecast}}


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/report")
def report(territory: str = "RU", weeks: int = Query(26, ge=8, le=104), breakdown_days: int = Query(90, ge=7, le=365),
           section: int | None = Query(None, ge=2, le=22), user: CurrentUser = Depends(analyst)) -> Response:
    """Отчёт в Excel из тех же данных, что дашборд."""
    data = subject(territory=territory, weeks=weeks, section=section, breakdown_days=breakdown_days, user=user)
    if not data.get("ready"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Витрины ещё не рассчитаны, отчёт не из чего собрать")
    name = f"Спрос на ДПО. {data['territory']['name']}, {data['kpi']['week_end'].strftime('%d.%m.%Y')}.xlsx"
    return Response(reports.build(data), media_type=XLSX_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


_files_cache: dict = {"at": 0.0, "value": None}
_files_lock = threading.Lock()


def _files_size() -> dict:
    """Объём сырых файлов на диске, кеш на 5 минут."""
    with _files_lock:
        if _files_cache["value"] is not None and time.monotonic() - _files_cache["at"] < 300:
            return _files_cache["value"]
        total, count = 0, 0
        root = paths.runtime_root() / "files"
        if root.exists():
            for folder, _, names in os.walk(root):
                for name in names:
                    try:
                        total += os.path.getsize(os.path.join(folder, name))
                        count += 1
                    except OSError:
                        pass
        _files_cache.update(at=time.monotonic(), value={"bytes": total, "count": count})
        return _files_cache["value"]


@router.get("/ops")
def ops(days: int = Query(30, ge=7, le=180), user: CurrentUser = Depends(engineer)) -> dict:
    since = _msk_today() - timedelta(days=days - 1)
    with connection(user.role) as conn:
        sources = conn.execute(
            """select s.code, s.name, s.is_enabled, s.schedule_cron, h.watermark, h.last_run_status, h.last_run_at, h.last_success_at,
                      (extract(epoch from (now() - h.last_success_at)) / 3600)::float8 as hours_since_success,
                      coalesce(h.runs_30d, 0) as runs_30d, coalesce(h.failed_30d, 0) as failed_30d,
                      h.success_share_30d::float8 as success_share_30d, coalesce(h.received_30d, 0) as received_30d,
                      coalesce(h.rejected_30d, 0) as rejected_30d, h.rejected_share_30d::float8 as rejected_share_30d,
                      h.avg_duration_sec_30d::float8 as avg_duration_sec_30d,
                      (select r.status from meta.load_runs r where r.source_code = s.code and r.status in ('queued', 'running')
                        order by r.id desc limit 1) as active_status,
                      (select count(*) from meta.load_runs r where r.source_code = s.code and r.status = 'failed'
                          and r.queued_at >= now() - interval '24 hours') as failed_24h
                 from meta.sources s left join mart.source_health h on h.source_code = s.code
                order by s.name""").fetchall()
        rules = {r["source"]: r for r in conn.execute(
            """select params ->> 'source' as source, (params ->> 'max_hours')::float8 as max_hours, severity
                 from meta.quality_rules where check_type = 'freshness' and is_enabled and params ? 'max_hours'""").fetchall()}
        daily = conn.execute(
            """select d.day, d.source_code, d.runs, d.failed, d.cancelled, d.received, d.rejected, d.total_duration_sec::float8 as duration_sec
                 from mart.load_runs_daily d where d.day >= %s order by d.day, d.source_code""", (since,)).fetchall()
        problems = conn.execute(
            f"""select r.id, r.source_code, {run_title()} as source_name, r.status, r.trigger_type, r.queued_at, r.finished_at,
                      r.records_received, r.records_rejected, r.error_message
                 from meta.load_runs r join meta.sources s on s.code = r.source_code
                where r.status in ('failed', 'partial', 'cancelled') order by r.id desc limit 10""").fetchall()
        quality = conn.execute(
            """select rule_code, rule_name, check_type, severity, status, checked_count, failed_count,
                      failed_share::float8 as failed_share, checked_at, open_quarantine
                 from mart.quality_summary""").fetchall()
        quality_run = conn.execute(
            """select id, started_at, finished_at, rules_checked, rules_failed, new_quarantine, resolved_quarantine,
                      extract(epoch from (finished_at - started_at))::float8 as duration_sec
                 from meta.quality_runs order by id desc limit 1""").fetchone()
        quarantine = {r["status"]: r["n"] for r in conn.execute(
            "select status, count(*) as n from meta.quarantine group by status").fetchall()}
        # Неудачные расчёты видны только в журнале расчётов на вкладке «ETL-конвейер»
        forecast_runs = conn.execute(
            """select * from (
                   select r.id, r.status, r.trigger_type, r.started_at, r.finished_at, r.series_count, r.last_actual_day,
                          r.selected_model, r.message, r.target, r.frequency,
                          extract(epoch from (coalesce(r.finished_at, now()) - r.started_at))::float8 as duration_sec,
                          (select m.wape::float8 from mart.forecast_metrics m where m.forecast_run_id = r.id and m.territory_code = 'ALL'
                              and m.horizon_bucket = 'all' and m.model_code = r.selected_model) as wape_selected,
                          (select m.wape::float8 from mart.forecast_metrics m where m.forecast_run_id = r.id and m.territory_code = 'ALL'
                              and m.horizon_bucket = 'all'
                              and m.model_code = case when r.frequency = 'month' then 'naive' else 'seasonal_naive' end) as wape_baseline,
                          row_number() over (partition by r.target order by r.id desc) as rn
                     from meta.forecast_runs r where r.status <> 'failed') x
                where rn <= 20 order by id desc""").fetchall()
        last_forecast = conn.execute("select status, message from meta.forecast_runs order by id desc limit 1").fetchone()
        forecast_targets = conn.execute("select code, name from mart.forecast_targets order by sort_order").fetchall()
        refreshes = conn.execute(
            "select finished_at, duration_ms from meta.mart_refreshes order by id desc limit 30").fetchall()
        # На pg_database_size у групповых ролей нет прав, считается объём таблиц
        storage = conn.execute(
            """select coalesce(sum(pg_total_relation_size(c.oid)), 0)::bigint as db_bytes
                 from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where c.relkind in ('r', 'm') and n.nspname in ('app', 'raw', 'stg', 'core', 'mart', 'meta')""").fetchone()
        tables = conn.execute(
            # Оценка планировщика (pg_class.reltuples). Счётчик n_live_tup обнуляется после аварийной остановки сервера
            f"""select n.nspname || '.' || c.relname as name, {ROWS_ESTIMATE} as rows, pg_total_relation_size(c.oid) as bytes
                  from pg_class c join pg_namespace n on n.oid = c.relnamespace
                 where c.relkind in ('r', 'm') and n.nspname in ('raw', 'stg', 'core', 'mart', 'meta')
                 order by pg_total_relation_size(c.oid) desc limit 8""").fetchall()

    alerts = []
    try:
        failures = service.scheduler.failure_notices() if service.scheduler else {}
    except Exception:  # noqa: BLE001 – без сообщений о причине дашборд всё равно показывает счётчики
        failures = {}
    for s in sources:
        norm = rules.get(s["code"], {}).get("max_hours") or FRESHNESS_NORM_HOURS.get(s["code"])
        s["norm_hours"] = norm
        if not s["is_enabled"]:
            s["freshness"] = "disabled"
        elif s["last_success_at"] is None:
            s["freshness"] = "never"
            alerts.append({"level": "warning", "area": "Источники", "text": f"{s['name']} – успешных загрузок не было"})
        elif norm and s["hours_since_success"] > norm:
            s["freshness"] = "stale"
            level = "error" if rules.get(s["code"], {}).get("severity") == "error" else "warning"
            alerts.append({"level": level, "area": "Источники",
                           "text": f"{s['name']} – данные не обновлялись {s['hours_since_success']:.0f} ч при норме {norm:.0f} ч"})
        else:
            s["freshness"] = "ok"
        failure = failures.get(s["code"])
        s["failure"] = failure
        if failure:
            # Сбой, который система устранит сама, – замечание, остальные требуют вмешательства инженера
            alerts.append({"level": failure["level"], "area": s["name"], "text": failure["message"],
                           "upload": {"year": failure["upload_year"], "run_id": failure["run_id"]}
                           if failure.get("upload_year") else None})
        elif s["failed_24h"]:
            alerts.append({"level": "warning", "area": "Загрузки",
                           "text": f"{s['name']} – неуспешных загрузок за сутки {s['failed_24h']}, последняя загрузка прошла"})
        if s["active_status"]:
            alerts.append({"level": "info", "area": "Загрузки",
                           "text": f"{s['name']} – загрузка {'выполняется' if s['active_status'] == 'running' else 'в очереди'}"})

    failed_rules = [q for q in quality if q["status"] == "failed"]
    warning_rules = [q for q in quality if q["status"] == "warning"]
    if failed_rules:
        alerts.append({"level": "error", "area": "Качество",
                       "text": f"Правил уровня «ошибка» с нарушениями {len(failed_rules)} ({', '.join(q['rule_name'] for q in failed_rules[:3])}{'…' if len(failed_rules) > 3 else ''})"})
    if warning_rules:
        alerts.append({"level": "warning", "area": "Качество", "text": f"Правил уровня «предупреждение» с нарушениями {len(warning_rules)}"})
    # При переполнении диска PostgreSQL останавливается, предупреждение – заранее
    disk = shutil.disk_usage(paths.runtime_root())
    min_free = get_settings().storage.min_free_gb
    if disk.free < min_free * 1024 ** 3:
        alerts.append({"level": "error" if disk.free < min_free * 1024 ** 3 / 2 else "warning", "area": "Хранение",
                       "text": f"На диске рабочего каталога свободно {disk.free / 1024 ** 3:.1f} ГБ, порог {min_free:g} ГБ".replace(".", ","),
                       "details": f"Рабочий каталог {paths.runtime_root()}. Освободите место или удалите старые резервные копии"})
    open_cases = quarantine.get("new", 0) + quarantine.get("in_review", 0)
    if open_cases:
        alerts.append({"level": "info", "area": "Качество", "text": f"Случаев в карантине, ждущих решения методиста, {open_cases}"})
    # Сбой внешнего сборщика иначе не виден
    collector = None
    try:
        collector = service.scheduler.collector_status() if service.scheduler else None
    except Exception:  # noqa: BLE001
        collector = None
    if collector and collector["notice"]:
        alerts.append({**collector["notice"], "area": "Сборщик вакансий"})
    # Прерванный закрытием программы расчёт не считается ошибкой
    if last_forecast and last_forecast["status"] == "failed" and last_forecast["message"] != INTERRUPTED:
        alerts.append({"level": "error", "area": "Прогноз",
                       "text": f"Последний расчёт прогноза завершился ошибкой. {last_forecast['message']}"})
    elif last_forecast and last_forecast["status"] == "insufficient_data":
        alerts.append({"level": "warning", "area": "Прогноз", "text": f"Прогноз не рассчитан. {last_forecast['message']}"})
    order = {"error": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda a: order[a["level"]])

    severity_order = {"failed": 0, "warning": 1}
    return {
        "generated_at": datetime.now(timezone.utc), "days": days, "since": since,
        "alerts": alerts, "sources": sources, "daily": daily, "problems": problems,
        "quality": {
            "counts": {k: sum(1 for q in quality if q["status"] == k) for k in ("passed", "warning", "failed", "skipped")},
            "open_quarantine": open_cases, "quarantine_by_status": quarantine, "last_run": quality_run,
            "top": sorted(failed_rules + warning_rules, key=lambda q: (severity_order[q["status"]], -q["failed_count"]))[:10],
        },
        "forecast_runs": list(reversed(forecast_runs)), "forecast_targets": forecast_targets, "collector": collector,
        "mart_refreshes": list(reversed(refreshes)),
        "storage": {"db_bytes": storage["db_bytes"], "files": _files_size(), "tables": tables,
                    "disk_free": disk.free, "disk_total": disk.total},
    }


@router.get("/lineage")
def lineage(user: CurrentUser = Depends(lineage_readers)) -> dict:
    with connection(user.role) as conn:
        nodes = conn.execute("select code, layer, name, description, object_ref from meta.lineage_nodes order by code").fetchall()
        edges = conn.execute("select from_code, to_code, transformation from meta.lineage_edges order by from_code, to_code").fetchall()
        health = {r["source_code"]: r for r in conn.execute(
            "select source_code, last_run_status, last_success_at from mart.source_health").fetchall()}
        stats = {r["name"]: r["rows"] for r in conn.execute(
            f"""select n.nspname || '.' || c.relname as name, {ROWS_ESTIMATE} as rows
                  from pg_class c join pg_namespace n on n.oid = c.relnamespace
                 where c.relkind in ('r', 'm') and n.nspname in ('raw', 'stg', 'core', 'mart', 'meta')""").fetchall()}
        mart_refreshed = conn.execute("select max(finished_at) as t from meta.mart_refreshes").fetchone()["t"]
        forecast_at = conn.execute("select max(finished_at) as t from meta.forecast_runs where status = 'success'").fetchone()["t"]
    for n in nodes:
        ref = n["object_ref"] or ""
        table = ".".join(ref.split(".")[:2]) if "." in ref else None
        n["rows"] = stats.get(table) if table else None
        n["updated_at"] = None
        if n["layer"] == "source":
            h = health.get(ref)
            n["updated_at"] = h["last_success_at"] if h else None
            n["last_status"] = h["last_run_status"] if h else None
        elif table and table.startswith("mart.forecast_"):
            n["updated_at"] = forecast_at
        elif table and table.startswith("mart."):
            n["updated_at"] = mart_refreshed
    return {"nodes": nodes, "edges": edges}
