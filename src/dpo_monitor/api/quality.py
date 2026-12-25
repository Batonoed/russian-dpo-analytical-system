"""API методиста. Правила и результаты проверок, карантин, версии бланка 1-ПК.
Автора решения фиксируют триггеры по set_config('dpo.user_id').
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.api.etl import run_title
from dpo_monitor.db.pool import connection
from dpo_monitor.etl.runner import marts_refresher, run_quality_and_marts

router = APIRouter(prefix="/api/quality", tags=["quality"])
methodist = require_role("methodist")
readers = require_role("methodist", "engineer")

ACTIONS = {"take": "in_review", "return": "new", "accept": "accepted", "correct": "corrected", "reject": "rejected"}

# Причина случая по meta.quarantine_cause (графа бланка 1-ПК, работодатель вакансии)
CAUSE_JOIN = """
      from meta.quarantine q
      join meta.quality_rules r on r.code = q.rule_code
      left join core.vacancies v on q.object_table = 'core.vacancies' and v.vacancy_id = q.record_key ->> 'vacancy_id'"""
CAUSE = "meta.quarantine_cause(q.object_table, r.params ->> 'kind', q.record_key, coalesce(v.employer_inn, v.employer_name))"
# Годы бланка, к которому относится соотношение. У разных редакций названия правил совпадают
FORM_YEARS = """(select case when f.valid_from_year = f.valid_to_year then f.valid_from_year::text
                             else f.valid_from_year || '–' || coalesce(f.valid_to_year::text, 'сейчас') end
                   from core.form_versions f where f.id = ({rule}.params ->> 'version_id')::bigint)"""
UNITS = {"rows_sum": "графа", "row_le": "графа", "cols_sum": "строка", "col_le": "строка"}
# Расхождение в долях от большего из итога и суммы слагаемых (контрольные соотношения и сверки 1-ПК)
SHARE = """abs(q.deviation) / nullif(greatest(abs((q.record_snapshot ->> 'total')::numeric),
                                            abs((q.record_snapshot ->> 'sum_parts')::numeric),
                                            abs((q.record_snapshot ->> 'value_aggregate')::numeric)), 0)"""
SHARES = {"le1": f"{SHARE} <= 0.01", "le5": f"{SHARE} <= 0.05", "gt5": f"{SHARE} > 0.05"}


class RuleUpdate(BaseModel):
    is_enabled: bool


class Decision(BaseModel):
    action: Literal["take", "return", "accept", "correct", "reject"]
    comment: str | None = Field(default=None, max_length=2000)
    corrected_value: float | None = None


class BulkDecision(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    action: Literal["take", "return", "accept", "reject"]
    comment: str | None = Field(default=None, max_length=2000)


class GroupDecision(BaseModel):
    rule_code: str = Field(max_length=200)
    cause: str = Field(max_length=200)
    action: Literal["take", "return", "accept", "reject"]
    comment: str | None = Field(default=None, max_length=2000)


class FilterDecision(BaseModel):
    rule: str | None = Field(default=None, max_length=200)
    cause: str | None = Field(default=None, max_length=200)
    year: int | None = Field(default=None, ge=2000, le=2100)
    share: Literal["le1", "le5", "gt5"] | None = None
    action: Literal["take", "return", "accept", "reject"]
    comment: str | None = Field(default=None, max_length=2000)


class RuleException(BaseModel):
    index: int = Field(ge=1, le=99)
    comment: str = Field(min_length=3, max_length=500)


def _as_user(conn, user: CurrentUser) -> None:
    conn.execute("select set_config('dpo.user_id', %s, true)", (str(user.id),))


def _db_error(exc: psycopg.Error) -> HTTPException:
    if isinstance(exc, psycopg.errors.RaiseException):
        return HTTPException(status.HTTP_409_CONFLICT, exc.diag.message_primary or "Операция запрещена")
    if isinstance(exc, psycopg.errors.CheckViolation):
        messages = {
            "quarantine_reject_comment_chk": "Для отклонения укажите причину в комментарии",
            "quarantine_corrected_chk": "Для исправления укажите новое значение",
            "quarantine_corrected_nonneg_chk": "Исправленное значение не может быть отрицательным",
        }
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                             messages.get(exc.diag.constraint_name or "", "Недопустимое значение"))
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return HTTPException(status.HTTP_403_FORBIDDEN, "Недостаточно прав")
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка базы данных")


def suspicion_text(reason: str | None, missing: list[int] | None, version: int | None, share) -> str | None:
    """Пояснение к подозрению на ошибку правила (meta.rule_suspicions)."""
    if reason == "caption_gap" and missing:
        parts = ", ".join(str(n) for n in missing)
        if len(missing) == 1:
            return (f"В редакции бланка №{version} то же соотношение включает слагаемое {parts}, оно есть и в этой "
                    "редакции. Вероятно, подпись бланка неполная")
        return (f"В редакции бланка №{version} то же соотношение включает слагаемые {parts}, они есть и в этой "
                "редакции. Вероятно, подпись бланка неполная")
    if reason == "high_failure" and share is not None:
        return f"Нарушено в {round(float(share) * 100)} % проверок. Вероятно, ошибка правила, а не данных"
    return None


@router.get("/rules")
def list_rules(check_type: str | None = None, origin: str | None = None, user: CurrentUser = Depends(readers)) -> list[dict]:
    role = user.role
    where, args = [], []
    if check_type:
        where.append("q.check_type = %s")
        args.append(check_type)
    if origin:
        where.append("q.origin = %s")
        args.append(origin)
    clause = ("where " + " and ".join(where)) if where else ""
    with connection(role) as conn:
        rules = conn.execute(
            f"""select q.code, q.name, {FORM_YEARS.format(rule="q")} as form_years, q.check_type, q.target_object,
                       q.description, q.severity, q.origin, q.params,
                       q.creates_quarantine, q.is_enabled,
                       r.status as last_status, r.checked_count, r.failed_count, r.measured_value, r.details, r.checked_at,
                       (select count(*) from meta.quarantine z where z.rule_code = q.code and z.status in ('new', 'in_review')) as open_quarantine,
                       s.reason as suspicion, s.missing as suspicion_missing, s.reference_version as suspicion_version,
                       s.failure_share as suspicion_share
                  from meta.quality_rules q
                  left join meta.rule_suspicions s on s.rule_code = q.code
                  left join lateral (select * from meta.quality_results x where x.rule_code = q.code
                                      order by x.checked_at desc, x.id desc limit 1) r on true
                  {clause}
                 order by case q.origin when 'builtin' then 0 else 1 end,
                          case r.status when 'failed' then 0 when 'warning' then 1 when 'passed' then 2 else 3 end, q.code""",
            args,
        ).fetchall()
    for rule in rules:
        rule["suspicion_text"] = suspicion_text(rule["suspicion"], rule.pop("suspicion_missing"),
                                                rule.pop("suspicion_version"), rule.pop("suspicion_share"))
    return rules


@router.patch("/rules/{code}")
def update_rule(code: str, body: RuleUpdate, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    with connection("methodist") as conn:
        row = conn.execute("update meta.quality_rules set is_enabled = %s where code = %s returning code",
                           (body.is_enabled, code)).fetchone()
        if not row:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Правило не найдено")
        audit(conn, request, user, "quality_rule.updated", "quality_rule", code, {"is_enabled": body.is_enabled})
    return {"ok": True}


@router.post("/rules/{code}/exceptions")
def add_exception(code: str, body: RuleException, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    """Исключает графу из контрольного соотношения, открытые случаи по ней принимаются."""
    try:
        with connection("methodist") as conn:
            _as_user(conn, user)
            rule = conn.execute("select origin, check_type, params from meta.quality_rules where code = %s", (code,)).fetchone()
            if not rule:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Правило не найдено")
            if rule["origin"] != "form_caption" or rule["check_type"] != "control_ratio":
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Исключение доступно только для контрольных соотношений бланка 1-ПК")
            kind = rule["params"].get("kind")
            unit = UNITS.get(kind, "графа")
            exceptions = list(rule["params"].get("exceptions") or [])
            if any(int(item["index"]) == body.index for item in exceptions):
                raise HTTPException(status.HTTP_409_CONFLICT, f"{unit.capitalize()} {body.index} уже исключена")
            exceptions.append({"index": body.index, "comment": body.comment, "by": user.login,
                               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            conn.execute("update meta.quality_rules set params = jsonb_set(params, '{exceptions}', %s) where code = %s",
                         (Jsonb(exceptions), code))
            comment = f"{unit.capitalize()} {body.index} исключена из контрольного соотношения. {body.comment}"
            closed = conn.execute(
                f"""update meta.quarantine set status = 'accepted', decision_comment = %s
                     where rule_code = %s and status in ('new', 'in_review')
                       and (record_key ->> '{"row_no" if kind in ("cols_sum", "col_le") else "col_no"}')::integer = %s""",
                (comment, code, body.index)).rowcount
            audit(conn, request, user, "quality_rule.exception_added", "quality_rule", code,
                  {"index": body.index, "comment": body.comment, "closed": closed})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    if closed:
        marts_refresher.request()
    return {"ok": True, "closed": closed, "unit": unit}


@router.delete("/rules/{code}/exceptions/{index}")
def drop_exception(code: str, index: int, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    with connection("methodist") as conn:
        rule = conn.execute("select params from meta.quality_rules where code = %s", (code,)).fetchone()
        if not rule:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Правило не найдено")
        exceptions = list(rule["params"].get("exceptions") or [])
        left = [item for item in exceptions if int(item["index"]) != index]
        if len(left) == len(exceptions):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Исключение не найдено")
        if left:
            conn.execute("update meta.quality_rules set params = jsonb_set(params, '{exceptions}', %s) where code = %s",
                         (Jsonb(left), code))
        else:
            conn.execute("update meta.quality_rules set params = params - 'exceptions' where code = %s", (code,))
        audit(conn, request, user, "quality_rule.exception_removed", "quality_rule", code, {"index": index})
    return {"ok": True}


@router.get("/rules/{code}/results")
def rule_results(code: str, limit: int = Query(30, ge=1, le=200), user: CurrentUser = Depends(readers)) -> list[dict]:
    with connection(user.role) as conn:
        return conn.execute(
            """select r.checked_at, r.status, r.checked_count, r.failed_count, r.measured_value, r.details, q.load_run_id,
                      q.started_by is not null as manual
                 from meta.quality_results r join meta.quality_runs q on q.id = r.quality_run_id
                where r.rule_code = %s order by r.checked_at desc, r.id desc limit %s""",
            (code, limit),
        ).fetchall()


@router.get("/runs")
def quality_runs(limit: int = Query(20, ge=1, le=200), user: CurrentUser = Depends(readers)) -> list[dict]:
    with connection(user.role) as conn:
        return conn.execute(
            f"""select r.id, r.load_run_id, {run_title("l", "s")} as source_name, u.login as started_by, r.started_at, r.finished_at,
                      extract(epoch from (r.finished_at - r.started_at))::float8 as duration_sec,
                      r.rules_checked, r.rules_failed, r.new_quarantine, r.resolved_quarantine
                 from meta.quality_runs r
                 left join meta.load_runs l on l.id = r.load_run_id
                 left join meta.sources s on s.code = l.source_code
                 left join app.users u on u.id = r.started_by
                order by r.id desc limit %s""",
            (limit,),
        ).fetchall()


@router.post("/runs")
def start_checks(request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    try:
        summary = run_quality_and_marts(user_id=user.id, role="methodist")
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    with connection("auth") as conn:
        audit(conn, request, user, "quality.checks_started", "quality_run", summary["id"], dict(summary))
    return summary


def _filters(state: str | None, rule: str | None, object_table: str | None, cause: str | None,
             year: int | None, share: str | None) -> tuple[str, list]:
    where, args = [], []
    if state == "open":
        where.append("q.status in ('new', 'in_review')")
    elif state:
        where.append("q.status = %s")
        args.append(state)
    if rule:
        where.append("q.rule_code = %s")
        args.append(rule)
    if object_table:
        where.append("q.object_table = %s")
        args.append(object_table)
    if cause:
        where.append(f"{CAUSE} = %s")
        args.append(cause)
    if year:
        where.append("q.record_key ->> 'year' = %s")
        args.append(str(year))
    if share:
        where.append(SHARES[share])
    return ("where " + " and ".join(where)) if where else "", args


@router.get("/quarantine")
def list_quarantine(state: str | None = Query(None, alias="status"), rule: str | None = None, object_table: str | None = None,
                    cause: str | None = None, year: int | None = Query(None, ge=2000, le=2100),
                    share: Literal["le1", "le5", "gt5"] | None = None,
                    limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                    user: CurrentUser = Depends(methodist)) -> dict:
    clause, args = _filters(state, rule, object_table, cause, year, share)
    with connection("methodist") as conn:
        found = conn.execute(f"select count(*) as n {CAUSE_JOIN} {clause}", args).fetchone()["n"]
        items = conn.execute(
            f"""select q.id, q.rule_code, r.name as rule_name, {FORM_YEARS.format(rule="r")} as form_years, r.check_type,
                       q.object_table, q.record_key, q.problem, q.deviation,
                       round({SHARE}, 6)::float8 as deviation_share,
                       q.status, q.created_at, q.updated_at, a.login as assigned_to, d.login as decision_by, q.decision_at
                  {CAUSE_JOIN}
                  left join app.users a on a.id = q.assigned_to
                  left join app.users d on d.id = q.decision_by
                  {clause}
                 order by case q.status when 'in_review' then 0 when 'new' then 1 else 2 end, q.created_at desc, q.id desc
                 limit %s offset %s""",
            (*args, limit + 1, offset),
        ).fetchall()
        counts = conn.execute("select status, count(*) as n from meta.quarantine group by status").fetchall()
        rules = conn.execute(
            f"""select r.code, r.name, {FORM_YEARS.format(rule="r")} as form_years, z.open, z.total
                  from (select rule_code, count(*) filter (where status in ('new', 'in_review')) as open, count(*) as total
                          from meta.quarantine group by 1) z
                  join meta.quality_rules r on r.code = z.rule_code
                 order by z.open desc, z.total desc""").fetchall()
        years = [r["year"] for r in conn.execute(
            """select distinct (record_key ->> 'year')::integer as year from meta.quarantine
                where record_key ? 'year' and status in ('new', 'in_review') order by 1 desc""").fetchall()]
    return {"items": items[:limit], "has_more": len(items) > limit, "found": found,
            "counts": {row["status"]: row["n"] for row in counts}, "rules": rules, "years": years}


@router.post("/quarantine/filter-decision")
def decide_filter(body: FilterDecision, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    """Одно решение по всем открытым случаям отбора (правило, причина, год, доля расхождения)."""
    if not (body.rule or body.cause or body.year or body.share):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Задайте отбор – правило, год или долю расхождения")
    clause, args = _filters("open", body.rule, None, body.cause, body.year, body.share)
    try:
        with connection("methodist") as conn:
            _as_user(conn, user)
            done = conn.execute(
                f"""update meta.quarantine t
                       set status = %s,
                           decision_comment = case when %s in ('accepted', 'rejected') then %s else t.decision_comment end
                     where t.id in (select q.id {CAUSE_JOIN} {clause})""",
                (ACTIONS[body.action], ACTIONS[body.action], body.comment, *args)).rowcount
            audit(conn, request, user, "quarantine.filter_decision", "quarantine", None,
                  {"action": body.action, "count": done, "comment": body.comment,
                   "filter": body.model_dump(exclude={"action", "comment"}, exclude_none=True)})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    if body.action in ("accept", "reject"):
        marts_refresher.request()
    return {"ok": True, "updated": done}


@router.get("/quarantine/groups")
def quarantine_groups(state: str = Query("open", alias="status"), limit: int = Query(30, ge=1, le=100),
                      user: CurrentUser = Depends(methodist)) -> list[dict]:
    """Случаи, сведённые по общей причине."""
    open_only = "and q.status in ('new', 'in_review')" if state == "open" else ""
    with connection("methodist") as conn:
        groups = conn.execute(
            f"""with base as (
                    select q.id, q.rule_code, r.name as rule_name, {FORM_YEARS.format(rule="r")} as form_years,
                           r.check_type, r.origin, r.params, q.object_table,
                           q.status, q.problem, q.deviation, q.created_at, q.record_key, {CAUSE} as cause,
                           case when q.object_table = 'core.vacancies' then coalesce(v.employer_name, 'индивидуальный предприниматель')
                                when q.object_table = 'core.form_1pk_values' then label.caption end as cause_label
                    {CAUSE_JOIN}
                    left join lateral (
                        select case when r.params ->> 'kind' in ('cols_sum', 'col_le')
                                    then (select f.name from core.form_rows f
                                           where f.section_code = q.record_key ->> 'section_code'
                                             and f.row_no = (q.record_key ->> 'row_no')::integer
                                             and f.version_id = coalesce((r.params ->> 'version_id')::bigint, f.version_id)
                                           order by f.version_id desc limit 1)
                                    else (select f.caption from core.form_columns f
                                           where f.section_code = q.record_key ->> 'section_code'
                                             and f.col_no = (q.record_key ->> 'col_no')::integer
                                             and f.version_id = coalesce((r.params ->> 'version_id')::bigint, f.version_id)
                                           order by f.version_id desc limit 1) end as caption) label
                         on q.object_table = 'core.form_1pk_values'
                    where true {open_only})
                select rule_code, cause, max(rule_name) as rule_name, max(form_years) as form_years,
                       max(check_type) as check_type, max(origin) as origin,
                       max(object_table) as object_table, max(cause_label) as cause_label, max(params ->> 'kind') as kind,
                       max(params ->> 'expression') as expression,
                       count(*) filter (where status in ('new', 'in_review')) as open, count(*) as total,
                       count(distinct record_key ->> 'territory_code') as territories,
                       min((record_key ->> 'year')::integer) as year_min, max((record_key ->> 'year')::integer) as year_max,
                       max(abs(deviation)) as max_deviation, max(created_at) as last_created,
                       (array_agg(problem order by id))[1] as sample,
                       (select jsonb_build_object('reason', s.reason, 'missing', s.missing, 'version', s.reference_version,
                                                  'share', s.failure_share)
                          from meta.rule_suspicions s where s.rule_code = base.rule_code) as suspicion
                  from base where cause is not null
                 group by rule_code, cause
                having count(*) filter (where status in ('new', 'in_review')) > 0
                 order by count(*) filter (where status in ('new', 'in_review')) desc, count(*) desc
                 limit %s""", (limit,)).fetchall()
    for group in groups:
        found = group.pop("suspicion") or {}
        group["suspicion_text"] = suspicion_text(found.get("reason"), found.get("missing"), found.get("version"), found.get("share"))
        kind, _, value = group["cause"].partition(":")
        group["can_exclude"] = group["origin"] == "form_caption" and group["check_type"] == "control_ratio" and kind in ("col", "row")
        group["unit"] = UNITS.get(group["kind"] or "")
        group["index"] = int(value) if kind in ("col", "row") and value.isdigit() else None
    return groups


@router.post("/quarantine/group")
def decide_group(body: GroupDecision, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    """Одно решение по всем открытым случаям причины."""
    try:
        with connection("methodist") as conn:
            _as_user(conn, user)
            done = conn.execute(
                f"""update meta.quarantine t
                       set status = %s,
                           decision_comment = case when %s in ('accepted', 'rejected') then %s else t.decision_comment end
                     where t.id in (select q.id {CAUSE_JOIN}
                                     where q.rule_code = %s and q.status in ('new', 'in_review') and {CAUSE} = %s)""",
                (ACTIONS[body.action], ACTIONS[body.action], body.comment, body.rule_code, body.cause)).rowcount
            audit(conn, request, user, "quarantine.group_decision", "quality_rule", body.rule_code,
                  {"action": body.action, "cause": body.cause, "count": done, "comment": body.comment})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    if body.action in ("accept", "reject"):
        marts_refresher.request()
    return {"ok": True, "updated": done}


@router.get("/quarantine/{item_id}")
def quarantine_item(item_id: int, user: CurrentUser = Depends(methodist)) -> dict:
    with connection("methodist") as conn:
        item = conn.execute(
            """select q.*, r.name as rule_name, r.check_type, r.description as rule_description, r.params as rule_params,
                      a.login as assigned_login, d.login as decision_login
                 from meta.quarantine q
                 join meta.quality_rules r on r.code = q.rule_code
                 left join app.users a on a.id = q.assigned_to
                 left join app.users d on d.id = q.decision_by
                where q.id = %s""", (item_id,)).fetchone()
        if not item:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Случай не найден")
        item["history"] = conn.execute(
            """select h.old_status, h.new_status, h.changed_at, h.comment, u.login as changed_by
                 from meta.quarantine_history h left join app.users u on u.id = h.changed_by
                where h.quarantine_id = %s order by h.id""", (item_id,)).fetchall()
        key, params = item["record_key"], item["rule_params"]
        item["context"] = None
        if item["object_table"] == "core.form_1pk_values":
            territory = conn.execute("select name from core.territories where code = %s", (key["territory_code"],)).fetchone()
            labels = conn.execute(
                """select r.name as row_name, c.caption as col_caption, s.title as section_title
                     from core.form_submissions sub
                     join core.form_sections s on s.version_id = sub.version_id and s.section_code = %s
                     left join core.form_rows r on r.version_id = sub.version_id and r.section_code = %s and r.row_no = %s
                     left join core.form_columns c on c.version_id = sub.version_id and c.section_code = %s and c.col_no = %s
                    where sub.year = %s and sub.territory_code = %s""",
                (key["section_code"], key["section_code"], key["row_no"], key["section_code"], key["col_no"],
                 key["year"], key["territory_code"])).fetchone()
            current = None
            if params.get("kind"):
                is_rows = params["kind"] in ("rows_sum", "row_le")
                current = conn.execute(
                    "select meta.control_sum_deviation(%s::int, %s::text, %s::text, %s::text, %s::int, %s::int[], %s::int) as d",
                    (key["year"], key["territory_code"], key["section_code"], params["kind"], params["target"],
                     params["parts"], key["col_no"] if is_rows else key["row_no"])).fetchone()["d"]
            value = conn.execute(
                """select value from core.form_1pk_values where year = %s and territory_code = %s and section_code = %s
                      and row_no = %s and col_no = %s""",
                (key["year"], key["territory_code"], key["section_code"], key["row_no"], key["col_no"])).fetchone()
            item["context"] = {"territory": territory["name"] if territory else key["territory_code"],
                               **(labels or {}), "current_value": value["value"] if value else None,
                               "current_deviation": current}
    return item


def _apply(conn, item_id: int, action: str, comment: str | None, corrected_value: float | None) -> dict | None:
    return conn.execute(
        """update meta.quarantine
              set status = %s,
                  decision_comment = case when %s in ('accepted', 'corrected', 'rejected') then %s else decision_comment end,
                  corrected_value = case when %s = 'corrected' then %s else corrected_value end
            where id = %s returning id, status""",
        (ACTIONS[action], ACTIONS[action], comment, ACTIONS[action], corrected_value, item_id),
    ).fetchone()


@router.post("/quarantine/{item_id}/decision")
def decide(item_id: int, body: Decision, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    try:
        with connection("methodist") as conn:
            _as_user(conn, user)
            if body.action == "correct":
                target = conn.execute("select object_table from meta.quarantine where id = %s", (item_id,)).fetchone()
                if target and target["object_table"] != "core.form_1pk_values":
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                        "Исправление значения доступно только для показателей 1-ПК. Запись можно принять или отклонить")
            row = _apply(conn, item_id, body.action, body.comment, body.corrected_value)
            if not row:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Случай не найден")
            audit(conn, request, user, "quarantine.decision", "quarantine", item_id,
                  {"action": body.action, "comment": body.comment, "corrected_value": body.corrected_value})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    if body.action in ("accept", "correct", "reject"):
        marts_refresher.request()
    return {"ok": True, "status": row["status"]}


@router.post("/quarantine/bulk")
def decide_bulk(body: BulkDecision, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    try:
        with connection("methodist") as conn:
            _as_user(conn, user)
            done = 0
            for item_id in body.ids:
                if _apply(conn, item_id, body.action, body.comment, None):
                    done += 1
            audit(conn, request, user, "quarantine.bulk_decision", "quarantine", None,
                  {"action": body.action, "count": done, "comment": body.comment})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    if body.action in ("accept", "reject"):
        marts_refresher.request()
    return {"ok": True, "updated": done}


@router.get("/form-versions")
def form_versions(user: CurrentUser = Depends(methodist)) -> list[dict]:
    with connection("methodist") as conn:
        return conn.execute(
            """select v.id, v.form_code, v.valid_from_year, v.valid_to_year, v.approved_by, v.created_at, v.signature,
                      (select count(*) from core.form_sections s where s.version_id = v.id) as sections,
                      (select count(*) from core.form_rows r where r.version_id = v.id) as rows,
                      (select count(*) from core.form_columns c where c.version_id = v.id) as columns,
                      (select count(*) from meta.quality_rules q where q.origin = 'form_caption'
                          and (q.params ->> 'version_id')::bigint = v.id) as control_ratios,
                      (select count(*) from core.form_submissions s where s.version_id = v.id) as submissions
                 from core.form_versions v order by v.valid_from_year desc, v.id desc""").fetchall()


@router.get("/form-versions/{version_id}/sections/{section_code}")
def form_section(version_id: int, section_code: str, user: CurrentUser = Depends(methodist)) -> dict:
    with connection("methodist") as conn:
        section = conn.execute("select * from core.form_sections where version_id = %s and section_code = %s",
                               (version_id, section_code)).fetchone()
        if not section:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Раздел не найден")
        section["rows"] = conn.execute(
            "select row_no, name, indent from core.form_rows where version_id = %s and section_code = %s order by row_no",
            (version_id, section_code)).fetchall()
        section["columns"] = conn.execute(
            "select col_no, caption from core.form_columns where version_id = %s and section_code = %s order by col_no",
            (version_id, section_code)).fetchall()
        section["rules"] = conn.execute(
            """select q.code, q.params ->> 'expression' as expression, q.params ->> 'kind' as kind, q.is_enabled,
                      q.params -> 'exceptions' as exceptions,
                      r.status as last_status, r.checked_count, r.failed_count
                 from meta.quality_rules q
                 left join lateral (select * from meta.quality_results x where x.rule_code = q.code order by x.checked_at desc limit 1) r on true
                where q.origin = 'form_caption' and (q.params ->> 'version_id')::bigint = %s and q.params ->> 'section_code' = %s
                order by q.code""", (version_id, section_code)).fetchall()
    return section


@router.get("/form-versions/{version_id}/sections")
def form_sections(version_id: int, user: CurrentUser = Depends(methodist)) -> list[dict]:
    with connection("methodist") as conn:
        return conn.execute(
            """select s.section_code, s.title, s.units, s.sort_order,
                      (select count(*) from meta.quality_rules q where q.origin = 'form_caption'
                          and (q.params ->> 'version_id')::bigint = s.version_id and q.params ->> 'section_code' = s.section_code) as rules
                 from core.form_sections s where s.version_id = %s order by s.sort_order""", (version_id,)).fetchall()
