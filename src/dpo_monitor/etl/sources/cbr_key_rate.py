"""Ключевая ставка Банка России (SOAP DailyInfo, KeyRateXML).

Каждый запуск перезапрашивает 30 дней до метки на случай уточнений.
Параметры date_from и date_to – перезагрузка периода.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunContext, Source

SERVICE_URL = "https://www.cbr.ru/DailyInfoWebServ/DailyInfo.asmx"
FIRST_DATE = date(2013, 9, 13)
REFETCH_DAYS = 30
CHUNK_DAYS = 366
MSK = ZoneInfo("Europe/Moscow")

ENVELOPE = """<?xml version="1.0" encoding="utf-8"?>
<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
  <soap12:Body>
    <KeyRateXML xmlns="http://web.cbr.ru/">
      <fromDate>{date_from}T00:00:00</fromDate>
      <ToDate>{date_to}T00:00:00</ToDate>
    </KeyRateXML>
  </soap12:Body>
</soap12:Envelope>"""


def parse_key_rate(body: str) -> tuple[list[tuple[date, Decimal]], list[str]]:
    """Корректные записи и описания отклонённых."""
    root = ET.fromstring(body)
    records, rejected = [], []
    for kr in root.iter("KR"):
        dt_text, rate_text = kr.findtext("DT"), kr.findtext("Rate")
        try:
            rate_date = datetime.fromisoformat(dt_text).date()
            rate = Decimal(rate_text)
            if not (Decimal(0) <= rate <= Decimal(100)):
                raise ValueError("ставка вне диапазона 0–100")
            if rate_date < FIRST_DATE:
                raise ValueError("дата раньше введения ключевой ставки")
            records.append((rate_date, rate))
        except (TypeError, ValueError, InvalidOperation) as exc:
            rejected.append(f"DT={dt_text!r}, Rate={rate_text!r} – {exc}")
    return records, rejected


class CbrKeyRateSource(Source):
    code = "cbr_key_rate"
    name = "Ключевая ставка Банка России"
    description = "Ключевая ставка по датам."
    notes = ("Значения ключевой ставки по датам. Контекст спроса на дашборде, в модель прогноза не входит (на "
             "доступной истории давала ложную связь). Периодичность: ежедневно по рабочим дням.")
    access_method = "api"
    data_format = "xml"
    update_frequency = "По рабочим дням"
    default_schedule = "30 16 * * 1-5"

    def run(self, ctx: RunContext) -> None:
        today = datetime.now(MSK).date()
        if ctx.params.get("date_from"):
            start = max(FIRST_DATE, date.fromisoformat(ctx.params["date_from"]))
            end = min(today, date.fromisoformat(ctx.params.get("date_to") or today.isoformat()))
            ctx.info(f"Ручная перезагрузка периода {start} – {end}")
        else:
            watermark = ctx.get_watermark()
            start = max(FIRST_DATE, date.fromisoformat(watermark) - timedelta(days=REFETCH_DAYS)) if watermark else FIRST_DATE
            end = today
            ctx.info(f"Период загрузки {start} – {end} (метка {watermark or 'не задана, первая загрузка'})")
        if start > end:
            ctx.warning("Пустой период загрузки")
            return

        max_date: date | None = None
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=CHUNK_DAYS - 1))
            body_request = ENVELOPE.format(date_from=chunk_start.isoformat(), date_to=chunk_end.isoformat())
            response = ctx.http.post(SERVICE_URL, content=body_request.encode("utf-8"),
                                     headers={"Content-Type": "application/soap+xml; charset=utf-8"})
            records, rejected = parse_key_rate(response.text)
            for problem in rejected:
                ctx.warning(f"Запись отклонена – {problem}")
            with connection("etl") as conn:
                payload_id, is_new = ctx.save_payload(
                    conn, {"url": SERVICE_URL, "method": "KeyRateXML", "from": chunk_start.isoformat(), "to": chunk_end.isoformat()},
                    response.text, response.status_code, response.headers.get("content-type"))
                if is_new:
                    with conn.cursor() as cur:
                        cur.executemany(
                            "insert into stg.cbr_key_rate (payload_id, rate_date, rate, run_id) values (%s, %s, %s, %s) on conflict do nothing",
                            [(payload_id, d, r, ctx.run_id) for d, r in records])
                inserted = updated = 0
                for rate_date, rate in records:
                    row = conn.execute(
                        """insert into core.key_rate (rate_date, rate, first_run_id, last_run_id)
                           values (%s, %s, %s, %s)
                           on conflict (rate_date) do update set rate = excluded.rate, last_run_id = excluded.last_run_id
                           where core.key_rate.rate is distinct from excluded.rate
                           returning (xmax = 0) as inserted""",
                        (rate_date, rate, ctx.run_id, ctx.run_id),
                    ).fetchone()
                    if row is not None:
                        inserted += row["inserted"]
                        updated += not row["inserted"]
                ctx.stats.received += len(records) + len(rejected)
                ctx.stats.rejected += len(rejected)
                ctx.stats.inserted += inserted
                ctx.stats.updated += updated
                ctx.stats.unchanged += len(records) - inserted - updated
                if records:
                    chunk_max = max(d for d, _ in records)
                    max_date = max(max_date, chunk_max) if max_date else chunk_max
                    if not ctx.params.get("date_from"):
                        current = ctx.get_watermark()
                        if current is None or chunk_max.isoformat() > current:
                            ctx.set_watermark(conn, chunk_max.isoformat())
            ctx.info(f"{chunk_start} – {chunk_end}, записей {len(records)}, новых {inserted}, изменённых {updated}"
                     + ("" if is_new else " (ответ идентичен ранее полученному)"))
            chunk_start = chunk_end + timedelta(days=1)
        if max_date:
            ctx.info(f"Последняя дата в источнике {max_date}")
