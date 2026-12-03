"""API инженера данных. Источники, запуски загрузок, журналы."""
from __future__ import annotations

import re
from collections import deque
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from dpo_monitor import paths
from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.db.pool import connection
from dpo_monitor.etl import service
from dpo_monitor.etl.base import RunParamsError
from dpo_monitor.etl.failures import KINDS, kind_of
from dpo_monitor.etl.runner import RunAlreadyActive
from dpo_monitor.etl.sources.minobr_1pk import MIN_YEAR
from dpo_monitor.etl.scheduler import parse_cron

def run_title(r: str = "r", s: str = "s") -> str:
    """Название запуска для журналов. У сводов 1-ПК в скобках год, чтобы инженер видел, какой свод загружается."""
    return f"""case when {r}.source_code = 'minobr_1pk' then {s}.name || ' (' || coalesce(
                   (select string_agg(y, ', ' order by y) from jsonb_array_elements_text(
                        case when jsonb_typeof({r}.params -> 'years') = 'array' then {r}.params -> 'years' end) y),
                   case when {r}.params ->> 'reparse' = 'true' then 'повторный разбор'
                        when {r}.params ->> 'cells_only' = 'true' then 'разметка ячеек' end,
                   case when {r}.status in ('success', 'partial') then {r}.watermark_after end,
                   'последний опубликованный') || ')' else {s}.name end"""


router = APIRouter(prefix="/api/etl", tags=["etl"])
engineer = require_role("engineer")

RUN_COLUMNS = f"""r.id, r.source_code, {run_title()} as source_name, r.trigger_type, u.login as requested_by, r.status, r.params,
                 r.queued_at, r.started_at, r.finished_at,
                 extract(epoch from (coalesce(r.finished_at, now()) - r.started_at))::float8 as duration_sec,
                 r.bytes_received, r.bytes_total, r.bytes_total_estimated, r.speed_bps,
                 r.records_received, r.records_inserted, r.records_updated, r.records_unchanged, r.records_rejected,
                 r.watermark_before, r.watermark_after, r.error_message, r.error_kind"""


def with_failure(run: dict) -> dict:
    """Вид сбоя запуска понятным текстом и что делать инженеру."""
    kind = KINDS.get(kind_of(run) or "")
    run["error_title"] = kind["title"] if kind else None
    run["error_action"] = kind["action"] if kind else None
    return run
RUN_FROM = """meta.load_runs r join meta.sources s on s.code = r.source_code
              left join app.users u on u.id = r.requested_by"""


class SourceUpdate(BaseModel):
    is_enabled: bool | None = None
    schedule_cron: str | None = None
    clear_schedule: bool = False


class RunRequest(BaseModel):
    params: dict = {}


@router.get("/sources")
def list_sources(user: CurrentUser = Depends(engineer)) -> list[dict]:
    with connection("engineer") as conn:
        rows = conn.execute(
            f"""select s.code, s.name, s.description, s.access_method, s.data_format, s.update_frequency,
                       s.schedule_cron, s.is_enabled, w.value as watermark, w.updated_at as watermark_updated_at,
                       last.status as last_status, last.finished_at as last_finished_at, last.id as last_run_id,
                       (select max(finished_at) from meta.load_runs x
                         where x.source_code = s.code and x.status in ('success', 'partial')) as last_success_at
                  from meta.sources s
                  left join meta.watermarks w on w.source_code = s.code
                  left join lateral (select id, status, finished_at from meta.load_runs r
                                      where r.source_code = s.code order by r.queued_at desc limit 1) last on true
                 order by s.name"""
        ).fetchall()
    notices = service.scheduler.failure_notices() if service.scheduler else {}
    for row in rows:
        row["failure"] = notices.get(row["code"])
        row["implemented"] = service.runner is not None and row["code"] in service.runner.sources
        row["next_run_at"] = service.scheduler.next_run(row["code"]) if service.scheduler else None
        row["auto_check"] = service.scheduler.auto_check(row["code"]) if service.scheduler else None
    return rows


@router.patch("/sources/{code}")
def update_source(code: str, body: SourceUpdate, request: Request, user: CurrentUser = Depends(engineer)) -> dict:
    changes: dict[str, object] = {}
    if body.is_enabled is not None:
        changes["is_enabled"] = body.is_enabled
    if body.clear_schedule:
        changes["schedule_cron"] = None
    elif body.schedule_cron is not None:
        expression = " ".join(body.schedule_cron.split())
        try:
            parse_cron(expression)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Неверное расписание. {exc}") from exc
        changes["schedule_cron"] = expression
    if not changes:
        return {"ok": True}
    with connection("engineer") as conn:
        assignments = ", ".join(f"{column} = %s" for column in changes)
        row = conn.execute(f"update meta.sources set {assignments} where code = %s returning code",
                           (*changes.values(), code)).fetchone()
        if not row:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Источник не найден")
        audit(conn, request, user, "source.updated", "source", code, changes)
    if service.scheduler:
        service.scheduler.reload()
    return {"ok": True}


@router.post("/sources/{code}/runs", status_code=status.HTTP_202_ACCEPTED)
def start_run(code: str, body: RunRequest, request: Request, user: CurrentUser = Depends(engineer)) -> dict:
    if service.runner is None or code not in service.runner.sources:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Загрузчик источника не найден")
    try:
        service.runner.sources[code].validate_params(body.params)
    except RunParamsError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    try:
        run_id = service.runner.queue(code, "manual", role="engineer", user_id=user.id, params=body.params)
    except RunAlreadyActive as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Загрузка этого источника уже выполняется") from exc
    with connection("auth") as conn:
        audit(conn, request, user, "run.started", "run", run_id, {"source": code, "params": body.params})
    return {"run_id": run_id}


@router.get("/sources/minobr_1pk/years")
def pk_years(user: CurrentUser = Depends(engineer)) -> dict:
    """Загруженные своды 1-ПК по годам и годы, найденные на сайте при последней проверке."""
    with connection("engineer") as conn:
        loaded = conn.execute(
            """select year, count(*) as books, min(version_id) as version_id, max(loaded_at) as loaded_at
                 from core.form_submissions group by year order by year""").fetchall()
        site = conn.execute(
            """select l.message, l.logged_at from meta.run_log l join meta.load_runs r on r.id = l.run_id
                where r.source_code = 'minobr_1pk' and l.message like 'Найдены своды за годы %'
                order by l.id desc limit 1""").fetchone()
    site_years = [int(y) for y in re.findall(r"\d{4}", site["message"])] if site else None
    return {"loaded": loaded, "min_year": MIN_YEAR, "max_year": date.today().year,
            "site_years": site_years, "site_checked_at": site["logged_at"] if site else None}


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, request: Request, user: CurrentUser = Depends(engineer)) -> dict:
    if service.runner is None or not service.runner.cancel(run_id, user.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Запуск уже завершён или не найден")
    with connection("auth") as conn:
        audit(conn, request, user, "run.cancelled", "run", run_id)
    return {"ok": True}


@router.get("/runs")
def list_runs(source: str | None = None, run_status: str | None = Query(None, alias="status"),
              limit: int = Query(100, ge=1, le=500), user: CurrentUser = Depends(engineer)) -> list[dict]:
    where, args = [], []
    if source:
        where.append("r.source_code = %s")
        args.append(source)
    if run_status:
        where.append("r.status = %s")
        args.append(run_status)
    clause = ("where " + " and ".join(where)) if where else ""
    with connection("engineer") as conn:
        rows = conn.execute(f"select {RUN_COLUMNS} from {RUN_FROM} {clause} order by r.queued_at desc, r.id desc limit %s",
                            (*args, limit)).fetchall()
    return [with_failure(r) for r in rows]


@router.get("/runs/{run_id}")
def run_details(run_id: int, user: CurrentUser = Depends(engineer)) -> dict:
    with connection("engineer") as conn:
        run = conn.execute(f"select {RUN_COLUMNS} from {RUN_FROM} where r.id = %s", (run_id,)).fetchone()
        if not run:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Запуск не найден")
        run["log"] = conn.execute("select logged_at, level, message from meta.run_log where run_id = %s order by id",
                                  (run_id,)).fetchall()
    return with_failure(run)


@router.get("/logs")
def run_logs(level: str = Query("WARNING", pattern="^(INFO|WARNING|ERROR)$"), source: str | None = None,
             limit: int = Query(300, ge=1, le=2000), user: CurrentUser = Depends(engineer)) -> list[dict]:
    levels = {"INFO": ("INFO", "WARNING", "ERROR"), "WARNING": ("WARNING", "ERROR"), "ERROR": ("ERROR",)}[level]
    args: list[object] = [list(levels)]
    source_clause = ""
    if source:
        source_clause = "and r.source_code = %s"
        args.append(source)
    with connection("engineer") as conn:
        return conn.execute(
            f"""select l.id, l.logged_at, l.level, l.message, l.run_id, r.source_code, {run_title()} as source_name
                  from meta.run_log l join meta.load_runs r on r.id = l.run_id join meta.sources s on s.code = r.source_code
                 where l.level = any(%s) {source_clause}
                 order by l.id desc limit %s""",
            (*args, limit),
        ).fetchall()


@router.get("/system-log")
def system_log(lines: int = Query(300, ge=10, le=5000), user: CurrentUser = Depends(engineer)) -> dict:
    path = paths.logs_dir() / "app.log"
    if not path.exists():
        return {"lines": []}
    with path.open(encoding="utf-8", errors="replace") as handle:
        return {"lines": list(deque(handle, maxlen=lines))}
