"""Гостевой просмотр для рядового пользователя, без учётной записи и только на чтение.
Доступен, если его включил администратор. Запросы идут от роли dpo_guest, которой видны только сводные витрины.
"""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status

from dpo_monitor.db.pool import connection
from dpo_monitor.text import fold_case

router = APIRouter(prefix="/api/guest", tags=["guest"])

DAILY_LIMIT = 31       # периоды не длиннее показываются по дням, остальные по неделям
PERIODS_CACHED = 16
SEARCH_LIMIT = 20
KIND_ORDER = "case kind when 'country' then 0 when 'federal_district' then 1 else 2 end"

# Разговорные названия и сокращения, которых нет в названиях вакансий
SYNONYMS = {
    "медсестра": "медицинская сестра", "медбрат": "медицинский брат", "воспитка": "воспитатель", "училка": "учитель",
    "айтишник": "программист", "сисадмин": "системный администратор", "кадровик": "специалист по кадрам",
    "завхоз": "заведующий хозяйством", "терапевт": "врач терапевт", "педиатр": "врач педиатр",
}


def _guest_enabled() -> bool:
    with connection("auth") as conn:
        row = conn.execute("select value from app.settings where key = 'guest.enabled'").fetchone()
    return bool(row) and row["value"] is True


def guest_access() -> None:
    if not _guest_enabled():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Просмотр без входа отключён администратором")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-zа-я0-9]+", fold_case(text))


def _stem(word: str) -> str:
    """Основа без окончания: «учителя» и «учитель» находят одно и то же."""
    return word[:-2] if len(word) > 6 else word[:-1] if len(word) > 4 else word


def match_rank(query: str, name: str) -> int | None:
    """0 – название или его часть через «/» начинается с запроса, 1 – есть все слова запроса,
    2 – нет одного слова из трёх и более, None – не подходит.
    """
    stems, present = [_stem(w) for w in _words(query)], _words(name)
    found = sum(any(p.startswith(s) for p in present) for s in stems)
    if not found or found < len(stems) - (len(stems) > 2):
        return None
    if found < len(stems):
        return 2
    return 0 if any(part[0].startswith(stems[0]) for part in map(_words, name.split("/")) if part) else 1


def search(query: str, rows: list[dict], limit: int = SEARCH_LIMIT) -> list[dict]:
    """Поиск по словам в любом порядке. Сначала начало названия, затем число вакансий."""
    query = query.strip()
    variants = [query]
    expanded = " ".join(SYNONYMS.get(w, w) for w in _words(query))
    if expanded and expanded != " ".join(_words(query)):
        variants.append(expanded)
    found = {}
    for variant in variants:
        for row in rows:
            rank = match_rank(variant, row["profession"])
            if rank is not None and rank < found.get(row["profession"], (9, None))[0]:
                found[row["profession"]] = (rank, row)
    ordered = sorted(found.values(), key=lambda x: (x[0], -x[1]["vacancies"], x[1]["profession"]))
    return [row for _, row in ordered[:limit]]


_names_lock = threading.Lock()
_names: OrderedDict = OrderedDict()


def _professions(conn, period: dict, code: str = "RU") -> list[dict]:
    """Профессии территории за период. Список меняется только с пересчётом витрин, последние запросы хранятся в памяти."""
    key = (period["refreshed_at"], period["from"], period["to"], code)
    with _names_lock:
        if key in _names:
            _names.move_to_end(key)
            return _names[key]
    rows = conn.execute("select profession, vacancies from mart.profession_period_list(%s, %s, %s)",
                        (period["from"], period["to"], code)).fetchall()
    with _names_lock:
        _names[key] = rows
        while len(_names) > PERIODS_CACHED:
            _names.popitem(last=False)
    return rows


def _period(conn, start: date | None, end: date | None) -> dict:
    """Период запроса в границах данных. Без дат – весь период."""
    if start and end and start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Начало периода позже конца")
    state = conn.execute("select refreshed_at, market_from, market_to from mart.data_status").fetchone()
    if state is None or state["market_to"] is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Данных о вакансиях пока нет")
    first, last = state["market_from"], state["market_to"]
    begin, finish = max(start or first, first), min(end or last, last)
    if begin > finish:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "За этот период данных нет")
    return {"from": begin, "to": finish, "refreshed_at": state["refreshed_at"]}


def _territory(conn, code: str) -> dict:
    row = conn.execute("""select code, name, kind, federal_district_code, federal_district_name from mart.dim_territory
                           where code = %s and kind in ('country', 'federal_district', 'region')""", (code,)).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Территория не найдена")
    return row


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


@router.get("/status")
def guest_status() -> dict:
    return {"enabled": _guest_enabled()}


@router.get("/start", dependencies=[Depends(guest_access)])
def start() -> dict:
    """Территории и период данных."""
    with connection("guest") as conn:
        state = conn.execute("select market_from, market_to, training_year from mart.data_status").fetchone()
        territories = conn.execute(
            f"""select code, name, kind from mart.dim_territory where kind in ('country', 'federal_district', 'region')
                 order by {KIND_ORDER}, name""").fetchall()
    return {"ready": bool(state and state["market_to"]), "state": state, "territories": territories}


@router.get("/professions", dependencies=[Depends(guest_access)])
def professions(q: str = Query("", max_length=100), territory: str = Query("RU", max_length=10),
                start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to")) -> dict:
    """Поиск профессии. Без запроса – самые частые вакансии территории."""
    with connection("guest") as conn:
        _territory(conn, territory)
        try:
            period = _period(conn, start, end)
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
            return {"items": []}  # данных за период нет, значит, и профессий не найдено
        local = _professions(conn, period, territory)
        if not q.strip():
            return {"items": [{**r, "local": r["vacancies"]} for r in local[:12]]}
        rows = _professions(conn, period)
    counts = {r["profession"]: r["vacancies"] for r in local}
    return {"items": [{**row, "local": counts.get(row["profession"])} for row in search(q, rows)]}


@router.get("/profession", dependencies=[Depends(guest_access)])
def profession(name: str = Query(max_length=300), territory: str = Query("RU", max_length=10),
               start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to")) -> dict:
    """Сведения о профессии. Если вакансий на территории мало, берётся округ, затем Россия."""
    with connection("guest") as conn:
        asked = _territory(conn, territory)
        period = _period(conn, start, end)
        span = (period["from"], period["to"])
        chain = [territory] + ([asked["federal_district_code"]] if asked["kind"] == "region" and asked["federal_district_code"] else [])
        chain += [] if territory == "RU" else ["RU"]
        rows = {r["territory_code"]: r for r in conn.execute(
            "select * from mart.profession_period(%s, %s, %s, %s)", (*span, name, chain)).fetchall()}
        used = next((c for c in chain if c in rows), None)
        if used is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "По этой профессии за период меньше 10 вакансий")
        step = 1 if (period["to"] - period["from"]).days < DAILY_LIMIT else 7
        dynamics = conn.execute("select * from mart.profession_period_dynamics(%s, %s, %s, %s, %s)", (*span, name, used, step)).fetchall()
        requirements = conn.execute(
            """select r.requirement as code, d.feature, d.name, r.vacancies
                 from mart.profession_period_requirements(%s, %s, %s, %s) r
                 join mart.dim_requirement d on d.code = r.requirement order by r.vacancies desc""", (*span, name, used)).fetchall()
        shown = _territory(conn, used)
    stats = rows[used]
    stats["required_share"] = _share(stats["required"], stats["vacancies"])
    return {"profession": name, "asked": asked, "territory": shown, "replaced": used != territory, "stats": stats,
            "period": {"from": period["from"], "to": period["to"]}, "step": step, "dynamics": dynamics, "requirements": requirements,
            "comparable": stats["required_salary_median"] is not None and stats["base_salary_median"] is not None}


@router.get("/map", dependencies=[Depends(guest_access)])
def profession_map(name: str = Query(max_length=300), start: date | None = Query(None, alias="from"),
                   end: date | None = Query(None, alias="to")) -> dict:
    """Профессия по субъектам, для карты и списка."""
    with connection("guest") as conn:
        period = _period(conn, start, end)
        rows = conn.execute(
            """select t.code, t.name, m.vacancies, m.required, m.salary_median
                 from mart.dim_territory t
                 left join mart.profession_period(%s, %s, %s) m on m.territory_code = t.code
                where t.kind = 'region' order by t.name""", (period["from"], period["to"], name)).fetchall()
    for r in rows:
        r["required_share"] = _share(r["required"], r["vacancies"]) if r["vacancies"] else None
    return {"profession": name, "period": {"from": period["from"], "to": period["to"]}, "regions": rows}


@router.get("/training", dependencies=[Depends(guest_access)])
def training(territory: str = Query("RU", max_length=10)) -> dict:
    """Сколько человек обучено по программам ДПО, по годам. Свод 1-ПК, данные годовые."""
    with connection("guest") as conn:
        current = _territory(conn, territory)
        rows = conn.execute(
            """select year, dimension, category, category_name, trained::float8 as trained, share::float8 as share, sort_order
                 from mart.pk_training_structure
                where territory_code = %s and program = 'all' order by year, sort_order""", (territory,)).fetchall()
    years: dict[int, dict] = {}
    for r in rows:
        year = years.setdefault(r["year"], {"year": r["year"], "pk": None, "pp": None})
        if r["dimension"] == "program" and r["category"] in ("pk", "pp"):
            year[r["category"]] = r["trained"]
    series = [y for y in years.values() if y["pk"] is not None or y["pp"] is not None]
    last = series[-1]["year"] if series else None
    details = [r for r in rows if r["dimension"] != "program" and r["share"] is not None]
    return {"territory": current, "years": series, "last_year": last, "details": details}
