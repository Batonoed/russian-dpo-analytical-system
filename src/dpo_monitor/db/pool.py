"""Пул подключений. Роль dpo_app на время запроса переключается (SET ROLE) в роль пользователя,
поэтому права проверяет и сама БД.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DB_ROLES = {
    "auth": "dpo_auth",
    "admin": "dpo_admin",
    "engineer": "dpo_engineer",
    "methodist": "dpo_methodist",
    "analyst": "dpo_analyst",
    "guest": "dpo_guest",
    "etl": "dpo_etl",
}

_pool: ConnectionPool | None = None


class PoolClosed(RuntimeError):
    """База ещё не открыта или закрыта на время восстановления из копии."""


def _reset(conn: psycopg.Connection) -> None:
    # Вне транзакции, иначе соединение вернётся в пул в состоянии INTRANS
    conn.autocommit = True
    conn.execute("reset role")
    conn.autocommit = False


def open_pool(dsn: str) -> None:
    global _pool
    _pool = ConnectionPool(dsn, min_size=1, max_size=10, kwargs={"row_factory": dict_row, "autocommit": False},
                           reset=_reset, open=True)
    _pool.wait(timeout=30)


def is_open() -> bool:
    return _pool is not None


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def connection(role: str) -> Iterator[psycopg.Connection]:
    """Транзакция от имени роли, фиксируется при выходе без исключений."""
    if _pool is None:
        raise PoolClosed("Пул подключений не открыт")
    with _pool.connection() as conn:
        conn.execute(sql.SQL("set role {}").format(sql.Identifier(DB_ROLES[role])))
        yield conn
