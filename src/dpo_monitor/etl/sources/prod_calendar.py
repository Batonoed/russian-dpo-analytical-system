"""Производственный календарь РФ (xmlcalendar.ru). Исключения из обычной недели разворачиваются на все дни года.

Прошлые годы грузятся один раз, текущий и следующий – при каждом запуске. Неопубликованный год
пропускается. Параметр years – конкретные годы.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunContext, Source
from dpo_monitor.etl.http import SourceUnavailable

URL = "https://xmlcalendar.ru/data/ru/{year}/calendar.xml"
FIRST_YEAR = 2013
MSK = ZoneInfo("Europe/Moscow")


def expand_year(year: int, xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    holidays = {h.get("id"): h.get("title") for h in root.iter("holiday")}
    exceptions = {}
    for day in root.iter("day"):
        month, dom = map(int, day.get("d").split("."))
        exceptions[date(year, month, dom)] = day
    rows = []
    current = date(year, 1, 1)
    while current.year == year:
        item = exceptions.get(current)
        weekend = current.weekday() >= 5
        if item is None:
            day_type = "weekend" if weekend else "workday"
            holiday, transferred = None, None
        else:
            kind = item.get("t")
            holiday = holidays.get(item.get("h")) if item.get("h") else None
            transferred = None
            if item.get("f"):
                # перенос выходного с даты того же года
                month, dom = map(int, item.get("f").split("."))
                transferred = date(year, month, dom)
            if kind == "1":
                day_type = "holiday" if holiday or not weekend else "weekend"
            elif kind == "2":
                day_type = "shortened"
            elif kind == "3":
                day_type = "transferred_workday"
            else:
                raise ValueError(f"{current} – неизвестный тип дня t={kind}")
        rows.append({"day": current, "day_type": day_type,
                     "is_workday": day_type in ("workday", "shortened", "transferred_workday"),
                     "holiday_name": holiday, "transferred_from": transferred})
        current += timedelta(days=1)
    return rows


class ProdCalendarSource(Source):
    code = "prod_calendar"
    name = "Производственный календарь РФ"
    description = "Рабочие и праздничные дни."
    notes = ("Рабочие, выходные, праздничные и сокращённые дни с переносами. Внешний фактор модели прогноза, "
             "известен заранее на весь горизонт прогноза. Периодичность: ежегодно (публикация осенью на следующий "
             "год), уточнения по мере выхода постановлений.")
    access_method = "api"
    data_format = "xml"
    update_frequency = "Ежегодно"
    default_schedule = "0 7 1 * *"

    def run(self, ctx: RunContext) -> None:
        this_year = datetime.now(MSK).year
        with connection("etl") as conn:
            loaded = {row["y"] for row in conn.execute(
                "select distinct extract(year from day)::int as y from core.calendar_days where is_official").fetchall()}
        if ctx.params.get("years"):
            years = sorted(int(y) for y in ctx.params["years"])
        else:
            years = [y for y in range(FIRST_YEAR, this_year + 2) if y not in loaded or y >= this_year]
        ctx.info(f"Годы к загрузке {', '.join(map(str, years)) or 'отсутствуют'}")

        for year in years:
            try:
                response = ctx.http.get(URL.format(year=year))
            except SourceUnavailable as exc:
                if "HTTP 404" in str(exc) and year > this_year:
                    ctx.info(f"{year} – календарь ещё не опубликован")
                    continue
                raise
            try:
                rows = expand_year(year, response.text)
            except (ET.ParseError, ValueError) as exc:
                ctx.stats.received += 1
                ctx.stats.rejected += 1
                ctx.warning(f"{year} – файл календаря не разобран, {exc}")
                continue
            with connection("etl") as conn:
                _, is_new = ctx.save_payload(conn, {"url": URL.format(year=year), "year": year}, response.text,
                                             response.status_code, response.headers.get("content-type"))
                inserted = updated = 0
                for row in rows:
                    result = conn.execute(
                        """insert into core.calendar_days (day, day_type, is_workday, holiday_name, transferred_from, is_official, last_run_id)
                           values (%(day)s, %(day_type)s, %(is_workday)s, %(holiday_name)s, %(transferred_from)s, true, %(run)s)
                           on conflict (day) do update set day_type = excluded.day_type, is_workday = excluded.is_workday,
                               holiday_name = excluded.holiday_name, transferred_from = excluded.transferred_from,
                               is_official = true, last_run_id = excluded.last_run_id
                           where (core.calendar_days.day_type, core.calendar_days.holiday_name, core.calendar_days.transferred_from, core.calendar_days.is_official)
                                 is distinct from (excluded.day_type, excluded.holiday_name, excluded.transferred_from, true)
                           returning (xmax = 0) as inserted""",
                        {**row, "run": ctx.run_id}).fetchone()
                    if result is not None:
                        inserted += result["inserted"]
                        updated += not result["inserted"]
                ctx.stats.received += len(rows)
                ctx.stats.inserted += inserted
                ctx.stats.updated += updated
                ctx.stats.unchanged += len(rows) - inserted - updated
                workdays = sum(1 for r in rows if r["is_workday"])
                current = ctx.get_watermark()
                if current is None or year > int(current):
                    ctx.set_watermark(conn, str(year))
            ctx.info(f"{year} – рабочих дней {workdays}, новых дней {inserted}, изменённых {updated}"
                     + ("" if is_new else " (файл не изменился)"))
