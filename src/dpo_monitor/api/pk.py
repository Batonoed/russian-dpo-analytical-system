"""API свода 1-ПК. Витрины для СППР, выгрузка параметров модели, сопоставление версий бланка."""
from __future__ import annotations

import csv
import io
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response

from dpo_monitor.api.deps import CurrentUser, require_role
from dpo_monitor.db.pool import connection
from dpo_monitor.safe_export import SafeCsvWriter
from dpo_monitor.text import fold_case

router = APIRouter(prefix="/api/pk", tags=["pk"])
mart_readers = require_role("analyst", "engineer")
core_readers = require_role("methodist", "engineer")


def _years_and_territories(conn, territory: str) -> tuple[list[int], list[dict]]:
    # Своды 2014–2017 годов есть только по РФ, поэтому годы зависят от территории
    years = [r["year"] for r in conn.execute(
        "select distinct year from mart.pk_model_params where territory_code = %s order by year", (territory,))]
    territories = conn.execute(
        """select code, name, kind, federal_district_code from mart.dim_territory
            where kind in ('country', 'federal_district', 'region')
            order by case kind when 'country' then 0 when 'federal_district' then 1 else 2 end, name""").fetchall()
    return years, territories


@router.get("/summary")
def summary(territory: str = "RU", year: int | None = None, user: CurrentUser = Depends(mart_readers)) -> dict:
    """Параметры, структура обучения и ресурсы по территории и году."""
    with connection(user.role) as conn:
        years, territories = _years_and_territories(conn, territory)
        if territory not in {t["code"] for t in territories}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Территория не найдена")
        if not years:
            return {"ready": False, "years": [], "territories": territories}
        year = year if year in years else years[-1]
        params = conn.execute(
            """select p.param_code, p.param_group, d.group_name, p.param_name, p.unit, d.description, p.sort_order,
                      max(p.value::float8) filter (where p.year = %s) as value,
                      jsonb_object_agg(p.year, p.value::float8) as series
                 from mart.pk_model_params p
                 join mart.dim_pk_measure d on d.mart = 'param' and d.item_code = p.param_code and d.group_code = p.param_group
                where p.territory_code = %s
                group by 1, 2, 3, 4, 5, 6, 7 order by p.sort_order""", (year, territory)).fetchall()
        structure = conn.execute(
            """select dimension, dimension_name, program, category, category_name, trained::float8 as trained,
                      share::float8 as share, sort_order
                 from mart.pk_training_structure where year = %s and territory_code = %s
                order by sort_order, program""", (year, territory)).fetchall()
        resources = conn.execute(
            """select r.resource_group, r.group_name, r.item_code, r.item_name, r.unit, r.value::float8 as value,
                      r.per_1000_trained::float8 as per_1000_trained, r.sort_order,
                      (select p.value::float8 from mart.pk_org_resources p where p.territory_code = r.territory_code
                          and p.item_code = r.item_code and p.year = r.year - 1) as previous
                 from mart.pk_org_resources r where r.year = %s and r.territory_code = %s order by r.sort_order""",
            (year, territory)).fetchall()
        refreshed = conn.execute("select refreshed_at from meta.mart_fingerprints where mart = 'pk'").fetchone() \
            if user.role == "engineer" else None
    current = next(t for t in territories if t["code"] == territory)
    return {"ready": True, "years": years, "year": year, "territories": territories, "territory": current,
            "params": params, "structure": structure, "resources": resources,
            "refreshed_at": refreshed["refreshed_at"] if refreshed else None}


@router.get("/indicators")
def indicators(q: str = Query("", max_length=100), section: str | None = None, territory: str = "RU",
               limit: int = Query(100, ge=1, le=500), user: CurrentUser = Depends(mart_readers)) -> dict:
    """Показатели с рядом значений по годам, поиск по наименованию и коду."""
    where, args = [], []
    for word in fold_case(q).split():
        where.append("""(position(%s in mart.fold_case(i.name)) > 0 or position(%s in mart.fold_case(i.row_name)) > 0
                         or position(%s in mart.fold_case(i.col_caption)) > 0 or position(%s in i.code) > 0)""")
        args += [word] * 4
    if section:
        where.append("i.section_code = %s")
        args.append(section)
    clause = ("where " + " and ".join(where)) if where else ""
    with connection(user.role) as conn:
        years = [r["year"] for r in conn.execute(
            "select distinct year from mart.pk_panel where territory_code = %s order by year", (territory,))]
        rows = conn.execute(
            f"""select i.code, i.section_code, i.section_title, i.row_no, i.col_no, i.row_name, i.col_caption, i.name, i.unit,
                       i.first_year, i.last_year, i.years,
                       (select jsonb_object_agg(p.year, jsonb_build_object('value', p.value, 'state', p.value_state))
                          from mart.pk_panel p where p.indicator_code = i.code and p.territory_code = %s) as values
                  from mart.dim_pk_indicator i {clause}
                 order by string_to_array(i.section_code, '.')::int[], i.row_no, i.col_no, i.code
                 limit %s""", (territory, *args, limit + 1)).fetchall()
        sections = conn.execute(
            """select section_code, min(section_title) as title, count(*) as indicators
                 from mart.dim_pk_indicator group by 1 order by string_to_array(section_code, '.')::int[]""").fetchall()
    return {"years": years, "items": rows[:limit], "has_more": len(rows) > limit, "sections": sections}


def _number(value: Decimal | None, decimal_comma: bool) -> str:
    if value is None:
        return ""
    text = format(value.normalize(), "f") if value == value.to_integral() else format(value, "f").rstrip("0").rstrip(".")
    return text.replace(".", ",") if decimal_comma else text


@router.get("/params.csv")
def params_csv(years: str | None = Query(None, description="годы через запятую, по умолчанию все"),
               territories: str | None = Query(None, description="коды территорий через запятую, по умолчанию все"),
               layout: str = Query("long", pattern="^(long|wide|dictionary)$"),
               delimiter: str = Query("comma", pattern="^(comma|semicolon)$"),
               user: CurrentUser = Depends(mart_readers)) -> Response:
    """Параметры модели в CSV.

    layout – long (строка на параметр), wide (параметры в столбцах) или dictionary (формулы).
    delimiter=semicolon – вариант для Excel с «;», десятичной запятой и меткой UTF-8.
    """
    excel = delimiter == "semicolon"
    year_list = [int(y) for y in years.split(",") if y.strip().isdigit()] if years else None
    territory_list = [t.strip() for t in territories.split(",") if t.strip()] if territories else None
    buffer = io.StringIO()
    writer = SafeCsvWriter(csv.writer(buffer, delimiter=";" if excel else ",", lineterminator="\n"))
    with connection(user.role) as conn:
        if layout == "dictionary":
            writer.writerow(["param_code", "param_group", "param_name", "unit", "numerator", "minus", "denominator", "scale", "description"])
            for d in conn.execute("""select item_code, group_name, item_name, unit, plus_codes, minus_codes, den_codes, scale, description
                                       from mart.dim_pk_measure where mart = 'param' order by sort_order"""):
                writer.writerow([d["item_code"], d["group_name"], d["item_name"], d["unit"], " + ".join(d["plus_codes"]),
                                 " + ".join(d["minus_codes"]), " + ".join(d["den_codes"]), _number(d["scale"], excel),
                                 d["description"] or ""])
        else:
            where, args = [], []
            if year_list:
                where.append("p.year = any(%s)")
                args.append(year_list)
            if territory_list:
                where.append("p.territory_code = any(%s)")
                args.append(territory_list)
            clause = ("where " + " and ".join(where)) if where else ""
            rows = conn.execute(
                f"""select p.year, p.territory_code, t.name as territory_name, t.kind, p.param_group, p.param_code, p.param_name,
                           p.unit, p.value, p.sort_order
                      from mart.pk_model_params p join mart.dim_territory t on t.code = p.territory_code {clause}
                     order by p.year, case t.kind when 'country' then 0 when 'federal_district' then 1 else 2 end,
                              t.name, p.sort_order""", args).fetchall()
            if not rows:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Нет параметров для выбранных лет и территорий")
            if layout == "long":
                writer.writerow(["year", "territory_code", "territory_name", "param_group", "param_code", "param_name", "unit", "value"])
                for r in rows:
                    writer.writerow([r["year"], r["territory_code"], r["territory_name"], r["param_group"], r["param_code"],
                                     r["param_name"], r["unit"], _number(r["value"], excel)])
            else:
                codes = list(dict.fromkeys(r["param_code"] for r in sorted(rows, key=lambda r: r["sort_order"])))
                table: dict[tuple, dict] = {}
                for r in rows:
                    table.setdefault((r["year"], r["territory_code"], r["territory_name"]), {})[r["param_code"]] = r["value"]
                writer.writerow(["year", "territory_code", "territory_name", *codes])
                for (year, code, name), values in table.items():
                    writer.writerow([year, code, name, *(_number(values.get(c), excel) for c in codes)])
    content = buffer.getvalue()
    name = f"Параметры модели 1-ПК ({'справочник' if layout == 'dictionary' else layout}).csv"
    return Response(("\ufeff" if excel else "") + content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@router.get("/mapping")
def mapping(user: CurrentUser = Depends(core_readers)) -> dict:
    """Сопоставление ячеек каждой версии бланка с показателями по разделам и способам."""
    with connection(user.role) as conn:
        versions = conn.execute(
            """select v.id, v.valid_from_year, v.valid_to_year,
                      count(c.*) filter (where c.is_input) as input_cells, count(c.*) filter (where not c.is_input) as x_cells
                 from core.form_versions v left join core.form_cells c on c.version_id = v.id
                group by v.id order by v.valid_to_year desc""").fetchall()
        sections = conn.execute(
            """select m.version_id, m.section_code, count(*) as cells,
                      count(*) filter (where m.match_method = 'defined') as defined,
                      count(*) filter (where m.match_method = 'same') as same,
                      count(*) filter (where m.match_method = 'label') as label,
                      count(*) filter (where m.match_method = 'leaf') as leaf,
                      count(*) filter (where m.match_method = 'expert') as expert,
                      count(*) filter (where m.match_method = 'new') as new
                 from core.pk_indicator_cells m
                group by 1, 2 order by 1, string_to_array(m.section_code, '.')::int[]""").fetchall()
        total = conn.execute("select count(*) as n from core.pk_indicators").fetchone()["n"]
    return {"versions": versions, "sections": sections, "indicators": total}
