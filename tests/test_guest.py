"""Гостевой просмотр. Поиск профессий, закрытый по умолчанию доступ, права роли в БД."""
import re
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dpo_monitor.api import guest
from dpo_monitor.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
ROWS = [{"profession": p, "vacancies": n} for p, n in [
    ("Медицинская сестра", 900), ("Медицинская сестра палатная", 400), ("Старшая медицинская сестра", 100),
    ("Учитель математики", 300), ("Учитель", 700), ("Инженер по охране труда", 200), ("Инженер", 800),
    ("Слесарь-сантехник", 150), ("Водитель автомобиля", 500), ("Преподаватель / Учитель", 5000)]]


def names(query):
    return [r["profession"] for r in guest.search(query, ROWS)]


def test_search_word_order_and_forms():
    assert names("сестра медицинская")[0] == "Медицинская сестра"
    assert names("учителя") == ["Преподаватель / Учитель", "Учитель", "Учитель математики"]
    assert names("охрана труда инженер") == ["Инженер по охране труда"]
    assert names("сантехник") == ["Слесарь-сантехник"]


def test_search_unfinished_word_and_synonym():
    assert names("вод") == ["Водитель автомобиля"]
    assert names("Медсестра")[0] == "Медицинская сестра"


def test_search_forgives_one_extra_word():
    assert names("старший инженер по охране труда")[0] == "Инженер по охране труда"
    assert names("медицинская физика") == []


def test_search_nothing_found():
    assert names("космонавт") == []
    assert names("%") == []


class _Conn:
    def __init__(self, enabled):
        self.enabled = enabled

    def execute(self, query, args=()):
        assert "app.settings" in query, "гостю отказано, витрины не читаются"
        return self

    def fetchone(self):
        return None if self.enabled is None else {"value": self.enabled}


@pytest.mark.parametrize("value", [None, False, "true"])
def test_closed_until_admin_allows(monkeypatch, value):
    @contextmanager
    def connection(role):
        assert role == "auth"
        yield _Conn(value)

    monkeypatch.setattr(guest, "connection", connection)
    client = TestClient(create_app())
    assert client.get("/api/guest/status").json() == {"enabled": False}
    for path in ("start", "professions", "profession?name=x", "map?name=x", "training"):
        assert client.get(f"/api/guest/{path}").status_code == 403, path


def test_every_data_route_is_guarded_and_read_only():
    for route in guest.router.routes:
        assert route.methods == {"GET"}
        guarded = guest.guest_access in [d.call for d in route.dependant.dependencies]
        assert guarded or route.path == "/api/guest/status"


def test_other_api_needs_login():
    client = TestClient(create_app())
    for path in ("/api/data/tables", "/api/dashboards/map", "/api/admin/users", "/api/pk/summary"):
        assert client.get(path).status_code == 401, path


def test_db_role_sees_only_marts():
    """Роли dpo_guest выданы чтение перечисленных витрин и функции со сводными числами, факты ей недоступны."""
    grants = []
    for path in sorted((ROOT / "sql").glob("*.sql")):
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        grants += [g for g in re.findall(r"\bgrant\b[^;]*;", text) if re.search(r"\bto\b[^;]*\bdpo_guest\b", g)]
    assert len(grants) == 3
    assert re.match(r"grant usage on schema mart to dpo_guest;", grants[0])
    tables = set(re.findall(r"\w+\.\w+", grants[1]))
    assert grants[1].startswith("grant select on ")
    assert tables == {"mart.profession_market", "mart.profession_weeks", "mart.profession_requirements", "mart.dim_requirement",
                      "mart.dim_territory", "mart.data_status", "mart.pk_training_structure"}
    assert grants[2].startswith("grant execute on function ")
    functions = set(re.findall(r"mart\.\w+", grants[2]))
    assert functions == {"mart.profession_period", "mart.profession_period_list", "mart.profession_period_dynamics",
                         "mart.profession_period_requirements"}


STATE = {"refreshed_at": 1, "market_from": date(2026, 9, 16), "market_to": date(2026, 12, 18)}


class _State:
    def __init__(self, state):
        self.state = state

    def execute(self, query, args=()):
        return self

    def fetchone(self):
        return self.state


def period(start=None, end=None, state=STATE):
    result = guest._period(_State(state), start, end)
    return result["from"], result["to"]


def test_period_stays_inside_data():
    whole = (STATE["market_from"], STATE["market_to"])
    assert period() == whole
    assert period(date(2020, 1, 1), date(2030, 1, 1)) == whole
    assert period(date(2026, 10, 1), date(2026, 10, 1)) == (date(2026, 10, 1), date(2026, 10, 1))
    assert period(date(2026, 11, 1)) == (date(2026, 11, 1), STATE["market_to"])


@pytest.mark.parametrize("args, code", [((date(2026, 11, 2), date(2026, 11, 1)), 422), ((date(2027, 1, 1), None), 404)])
def test_wrong_period(args, code):
    with pytest.raises(HTTPException) as error:
        period(*args)
    assert error.value.status_code == code


def test_no_data_yet():
    with pytest.raises(HTTPException) as error:
        period(state={**STATE, "market_to": None})
    assert error.value.status_code == 404
