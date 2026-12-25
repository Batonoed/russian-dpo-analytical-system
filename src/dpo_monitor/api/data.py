"""Просмотр и выгрузка таблиц. Доступ определяется правами роли в PostgreSQL,
имена таблиц и столбцов сверяются с каталогом.
"""
from __future__ import annotations

import csv
import io
import tempfile
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from psycopg import sql
from starlette.background import BackgroundTask

from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.db.pool import connection
from dpo_monitor.safe_export import SafeCsvWriter, xlsx_cell
from dpo_monitor.text import fold_case

router = APIRouter(prefix="/api/data", tags=["data"])
data_roles = require_role("engineer", "analyst")

SCHEMAS = ("raw", "stg", "core", "mart", "meta")
LAYER_TITLES = {"raw": "raw – приём без искажений", "stg": "stg – типизация и развёртка", "core": "core – ядро",
                "mart": "mart – витрины", "meta": "meta – служебный контур"}
XLSX_MAX_ROWS = 1_000_000
HIDDEN_COLUMNS = {("raw", "api_payloads", "body")}  # крупные тела ответов показываются только в выгрузке


def _tables(conn) -> list[dict]:
    return conn.execute(
        """select n.nspname as schema, c.relname as name, obj_description(c.oid, 'pg_class') as description,
                  case when c.reltuples >= 0 and c.relkind in ('r', 'm', 'p') then c.reltuples::bigint end as estimated_rows, c.relkind = 'v' or c.relkind = 'm' as is_view
             from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where n.nspname = any(%s) and c.relkind in ('r', 'v', 'm', 'p')
              and has_table_privilege(c.oid, 'SELECT')
            order by array_position(%s, n.nspname::text), c.relname""",
        (list(SCHEMAS), list(SCHEMAS)),
    ).fetchall()


def _columns(conn, schema: str, table: str) -> list[dict]:
    rows = conn.execute(
        """select a.attname as name, format_type(a.atttypid, a.atttypmod) as type, col_description(a.attrelid, a.attnum) as description
             from pg_attribute a join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace
            where n.nspname = %s and c.relname = %s and a.attnum > 0 and not a.attisdropped
              and has_column_privilege(a.attrelid, a.attnum, 'SELECT')
            order by a.attnum""",
        (schema, table),
    ).fetchall()
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Таблица не найдена или недоступна")
    return rows


def _split(full_name: str) -> tuple[str, str]:
    schema, _, table = full_name.partition(".")
    if schema not in SCHEMAS or not table:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Таблица не найдена или недоступна")
    return schema, table


def _query(schema: str, table: str, columns: list[dict], filter_column: str | None, filter_value: str | None,
           order_by: str | None, descending: bool, exact: bool = False) -> tuple[sql.Composed, list]:
    """Запрос строк таблицы. Отбор ищет часть текста без учёта регистра, exact – совпадение целиком (коды)."""
    names = [c["name"] for c in columns]
    where, args = sql.SQL(""), []
    if filter_column and filter_value:
        if filter_column not in names:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестный столбец фильтра")
        condition = " where {}::text = %s" if exact else " where position(%s in mart.fold_case({}::text)) > 0"
        where = sql.SQL(condition).format(sql.Identifier(filter_column))
        args.append(filter_value if exact else fold_case(filter_value))
    order = sql.SQL("")
    if order_by:
        if order_by not in names:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Неизвестный столбец сортировки")
        order = sql.SQL(" order by {} {} nulls last").format(sql.Identifier(order_by), sql.SQL("desc" if descending else "asc"))
    query = sql.SQL("select {} from {}.{}{}{}").format(
        sql.SQL(", ").join(sql.Identifier(n) for n in names), sql.Identifier(schema), sql.Identifier(table), where, order)
    return query, args


@router.get("/tables")
def list_tables(user: CurrentUser = Depends(data_roles)) -> list[dict]:
    with connection(user.role) as conn:
        tables = _tables(conn)
    for t in tables:
        t["layer"] = LAYER_TITLES[t["schema"]]
    return tables


@router.get("/tables/{full_name}")
def table_rows(full_name: str, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
               filter_column: str | None = None, filter_value: str | None = None, filter_exact: bool = False,
               order_by: str | None = None, desc: bool = False, user: CurrentUser = Depends(data_roles)) -> dict:
    schema, table = _split(full_name)
    with connection(user.role) as conn:
        columns = [c for c in _columns(conn, schema, table) if (schema, table, c["name"]) not in HIDDEN_COLUMNS]
        query, args = _query(schema, table, columns, filter_column, filter_value, order_by, desc, filter_exact)
        rows = conn.execute(sql.SQL("{} limit %s offset %s").format(query), (*args, limit + 1, offset)).fetchall()
        total = None
        if filter_value:
            count_query = sql.SQL("select count(*) as n from ({}) q").format(query)
            total = conn.execute(count_query, args).fetchone()["n"]
    return {"columns": columns, "rows": rows[:limit], "has_more": len(rows) > limit, "total_filtered": total}


def _cell(value):
    if isinstance(value, (list, dict)):
        return str(value)
    if isinstance(value, datetime) and value.tzinfo:
        return value.astimezone().isoformat(sep=" ", timespec="seconds")
    return value


@router.get("/tables/{full_name}/export")
def export_table(full_name: str, request: Request, fmt: str = Query("csv", pattern="^(csv|xlsx)$"),
                 filter_column: str | None = None, filter_value: str | None = None, filter_exact: bool = False,
                 order_by: str | None = None, desc: bool = False, check: bool = False,
                 user: CurrentUser = Depends(data_roles)):
    """Выгрузка таблицы с тем же отбором. check – только проверка, что таблица помещается на лист Excel."""
    schema, table = _split(full_name)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"{schema}.{table}_{stamp}.{fmt}"
    with connection(user.role) as conn:
        columns = _columns(conn, schema, table)
        query, args = _query(schema, table, columns, filter_column, filter_value, order_by, desc, filter_exact)
        if fmt == "xlsx":
            rows = conn.execute(sql.SQL("select count(*) as n from (select 1 from ({}) q limit %s) x").format(query),
                                (*args, XLSX_MAX_ROWS + 1)).fetchone()["n"]
            if rows > XLSX_MAX_ROWS:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "В таблице больше миллиона строк, на лист Excel они не помещаются. "
                                    "Задайте отбор или скачайте CSV")
        if check:
            return {"ok": True}
        audit(conn, request, user, "data.exported", "table", f"{schema}.{table}",
              {"format": fmt, "filter": {filter_column: filter_value} if filter_value else None})
    names = [c["name"] for c in columns]

    if fmt == "csv":
        def generate():
            buffer = io.StringIO()
            writer = SafeCsvWriter(csv.writer(buffer, delimiter=";"))
            buffer.write("﻿")  # метка UTF-8 для Excel
            writer.writerow(names)
            with connection(user.role) as conn, conn.cursor(name="export") as cursor:
                cursor.itersize = 5000
                cursor.execute(query, args)
                for row in cursor:
                    writer.writerow([_cell(row[n]) for n in names])
                    if buffer.tell() > 1_000_000:
                        yield buffer.getvalue().encode("utf-8")
                        buffer.seek(0)
                        buffer.truncate()
            yield buffer.getvalue().encode("utf-8")

        return StreamingResponse(generate(), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    import openpyxl

    workbook = openpyxl.Workbook(write_only=True)
    sheet = workbook.create_sheet(table[:31])
    sheet.append(names)
    with connection(user.role) as conn, conn.cursor(name="export") as cursor:
        cursor.itersize = 5000
        cursor.execute(query, args)
        for row in cursor:
            values = []
            for n in names:
                value = row[n] if isinstance(row[n], datetime) else _cell(row[n])
                if isinstance(value, datetime) and value.tzinfo:
                    # Excel не хранит часовой пояс
                    value = value.astimezone().replace(tzinfo=None)
                values.append(xlsx_cell(sheet, value))
            sheet.append(values)
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp.close()
    workbook.save(tmp.name)
    return FileResponse(tmp.name, filename=filename,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        background=BackgroundTask(lambda: __import__("os").unlink(tmp.name)))
