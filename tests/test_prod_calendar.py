"""Развёртка производственного календаря на все дни года."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.etl.sources.prod_calendar import expand_year  # noqa: E402

XML_2026 = """<?xml version="1.0" encoding="UTF-8"?>
<calendar year="2026" lang="ru" date="2025.09.30" country="ru">
  <holidays><holiday id="1" title="Новогодние каникулы"/><holiday id="6" title="День Победы"/></holidays>
  <days>
    <day d="01.01" t="1" h="1"/><day d="01.03" t="1" h="1"/><day d="01.09" t="1" f="01.03"/>
    <day d="04.30" t="2"/><day d="05.09" t="1" h="6"/><day d="05.11" t="1" f="05.09"/>
    <day d="11.01" t="3"/><day d="12.31" t="1" f="01.04"/>
  </days>
</calendar>"""


def test_expand_year():
    days = {row["day"]: row for row in expand_year(2026, XML_2026)}
    assert len(days) == 365
    assert days[date(2026, 1, 1)]["day_type"] == "holiday" and days[date(2026, 1, 1)]["holiday_name"] == "Новогодние каникулы"
    assert days[date(2026, 1, 9)]["day_type"] == "holiday" and days[date(2026, 1, 9)]["transferred_from"] == date(2026, 1, 3)
    assert days[date(2026, 4, 30)]["day_type"] == "shortened" and days[date(2026, 4, 30)]["is_workday"]
    assert days[date(2026, 5, 11)]["is_workday"] is False
    assert days[date(2026, 11, 1)]["day_type"] == "transferred_workday" and days[date(2026, 11, 1)]["is_workday"]
    assert days[date(2026, 12, 31)]["transferred_from"] == date(2026, 1, 4)
    assert days[date(2026, 9, 19)]["day_type"] == "weekend"      # суббота без исключений
    assert days[date(2026, 9, 17)]["day_type"] == "workday"      # четверг без исключений
