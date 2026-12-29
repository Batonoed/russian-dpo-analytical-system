"""Размеры таблиц запрашиваются у сервера не чаще раза в минуту."""
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dpo_monitor.db import sizes  # noqa: E402

ROWS = [{"schema": "core", "name": "core.vacancies", "rows": 10, "bytes": 700}, {"schema": "app", "name": "app.users", "rows": 3, "bytes": 200},
        {"schema": "mart", "name": "mart.vacancy_daily", "rows": None, "bytes": 100}]


class Conn:
    def __init__(self, started=None, release=None):
        self.calls, self.started, self.release = 0, started, release

    def execute(self, *args):
        self.calls += 1
        if self.started:
            self.started.set()
            assert self.release.wait(5)
        return self

    def fetchall(self):
        return ROWS


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(sizes.time, "monotonic", lambda: now["t"])
    sizes.forget()
    yield now
    sizes.forget()


def test_result_is_kept_for_a_minute(clock):
    conn = Conn()
    first = sizes.table_sizes(conn)
    assert first["total"] == 1000 and [t["name"] for t in first["tables"]] == ["core.vacancies", "mart.vacancy_daily"]
    clock["t"] += sizes.KEEP_SEC - 1
    assert sizes.table_sizes(conn) is first and conn.calls == 1
    clock["t"] += 1
    assert sizes.table_sizes(conn) is not first and conn.calls == 2
    sizes.forget()
    sizes.table_sizes(conn)
    assert conn.calls == 3


def test_others_take_previous_value_while_one_counts(clock):
    previous = sizes.table_sizes(Conn())
    clock["t"] += sizes.KEEP_SEC
    slow, second = Conn(threading.Event(), threading.Event()), Conn()
    worker = threading.Thread(target=sizes.table_sizes, args=(slow,))
    worker.start()
    assert slow.started.wait(5)
    assert sizes.table_sizes(second) is previous and second.calls == 0
    slow.release.set()
    worker.join(5)
    assert sizes.table_sizes(second) is not previous and second.calls == 0


def test_error_does_not_block_next_request():
    class Broken(Conn):
        def execute(self, *args):
            raise RuntimeError("нет соединения")

    with pytest.raises(RuntimeError):
        sizes.table_sizes(Broken())
    assert sizes.table_sizes(Conn())["total"] == 1000
