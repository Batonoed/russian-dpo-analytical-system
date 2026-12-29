"""Размеры таблиц базы. Сервер для них обходит все файлы таблиц, это 0,3 с и больше, поэтому ответ хранится минуту."""
from __future__ import annotations

import threading
import time

KEEP_SEC = 60
SCHEMAS = ("app", "raw", "stg", "core", "mart", "meta")

_lock = threading.Lock()
_cache: dict | None = None


def _read(conn) -> dict:
    # На pg_database_size у групповых ролей нет прав, считается объём таблиц. Число строк – оценка планировщика
    # (pg_class.reltuples), счётчик n_live_tup обнуляется после аварийной остановки сервера
    rows = conn.execute(
        """select n.nspname as schema, n.nspname || '.' || c.relname as name,
                  case when c.reltuples >= 0 then c.reltuples::bigint end as rows,
                  coalesce(pg_total_relation_size(c.oid), 0)::bigint as bytes
             from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where c.relkind in ('r', 'm') and n.nspname = any(%s)
            order by bytes desc, name""", (list(SCHEMAS),)).fetchall()
    return {"at": time.monotonic(), "total": sum(r["bytes"] for r in rows),
            "tables": [{"name": r["name"], "rows": r["rows"], "bytes": r["bytes"]} for r in rows if r["schema"] != "app"]}


def table_sizes(conn) -> dict:
    """total – объём всех таблиц, tables – таблицы данных по убыванию. Пока один запрос считает, другие берут прежнее."""
    global _cache
    known = _cache
    if known and time.monotonic() - known["at"] < KEEP_SEC:
        return known
    if not _lock.acquire(blocking=known is None):
        return known
    try:
        if _cache is known or _cache is None:
            _cache = _read(conn)
        return _cache
    finally:
        _lock.release()


def forget() -> None:
    """После восстановления из копии прежние размеры неверны."""
    global _cache
    _cache = None
