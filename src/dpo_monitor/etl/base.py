"""Базовые классы загрузчиков и контекст запуска."""
from __future__ import annotations

import hashlib
import logging
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from dpo_monitor.db.pool import connection
from dpo_monitor.etl.http import HttpClient

log = logging.getLogger("dpo_monitor.etl")


@dataclass
class RunStats:
    received: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0


class RunCancelled(Exception):
    """Загрузка отменена пользователем."""


@dataclass
class RunContext:
    run_id: int
    source_code: str
    params: dict
    stats: RunStats = field(default_factory=RunStats)
    watermark_after: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    # Загрузчик изменил данные для проверок и витрин, даже если сама загрузка не удалась
    derived_changed: bool = False

    def __post_init__(self) -> None:
        self.http = HttpClient(self.log, before_request=self.check_cancelled)

    def use_ca_bundle(self, path) -> None:
        """Доверять только своему набору корневых сертификатов (источник с ведомственным УЦ)."""
        self.http.close()
        self.http = HttpClient(self.log, before_request=self.check_cancelled, ca_bundle=path)

    def check_cancelled(self) -> None:
        """Точка проверки отмены перед запросами и между этапами."""
        if self.cancel_event.is_set():
            raise RunCancelled()

    def log(self, level: str, message: str) -> None:
        """Сообщение в meta.run_log и журнал приложения."""
        log.log(getattr(logging, level), "[%s #%s] %s", self.source_code, self.run_id, message)
        try:
            with connection("etl") as conn:
                conn.execute("insert into meta.run_log (run_id, level, message) values (%s, %s, %s)",
                             (self.run_id, level, message[:4000]))
        except Exception:  # журнал не должен ронять загрузку
            log.exception("Не удалось записать сообщение в meta.run_log")

    def info(self, message: str) -> None:
        self.log("INFO", message)

    def warning(self, message: str) -> None:
        self.log("WARNING", message)

    def get_watermark(self) -> str | None:
        with connection("etl") as conn:
            row = conn.execute("select value from meta.watermarks where source_code = %s", (self.source_code,)).fetchone()
        return row["value"] if row else None

    def set_watermark(self, conn, value: str) -> None:
        """Метка сдвигается в транзакции записи данных, иначе сбой между ними даст пропуск."""
        conn.execute(
            """insert into meta.watermarks (source_code, value, run_id) values (%s, %s, %s)
               on conflict (source_code) do update set value = excluded.value, run_id = excluded.run_id, updated_at = now()""",
            (self.source_code, value, self.run_id),
        )
        self.watermark_after = value

    def save_payload(self, conn, request: dict, body: str, http_status: int, content_type: str | None) -> tuple[int, bool]:
        """Сохраняет ответ в raw.api_payloads. Возвращает id и признак нового ответа."""
        sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        row = conn.execute(
            """insert into raw.api_payloads (source_code, run_id, request, http_status, content_type, body, body_sha256)
               values (%s, %s, %s, %s, %s, %s, %s)
               on conflict (source_code, body_sha256) do nothing
               returning id""",
            (self.source_code, self.run_id, Jsonb(request), http_status, content_type, body, sha),
        ).fetchone()
        if row:
            return row["id"], True
        existing = conn.execute("select id from raw.api_payloads where source_code = %s and body_sha256 = %s",
                                (self.source_code, sha)).fetchone()
        return existing["id"], False


class Source(ABC):
    code: str
    name: str
    description: str
    access_method: str
    data_format: str
    update_frequency: str
    default_schedule: str | None = None  # cron из пяти полей

    @abstractmethod
    def run(self, ctx: RunContext) -> None:
        """Загрузка. Метка сдвигается через ctx.set_watermark в транзакции записи,
        при недоступности источника – SourceUnavailable.
        """
