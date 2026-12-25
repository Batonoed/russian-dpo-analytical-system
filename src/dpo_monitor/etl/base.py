"""Базовые классы загрузчиков и контекст запуска."""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from dpo_monitor.db.pool import connection
from dpo_monitor.etl.http import HttpClient, TransferMeter

log = logging.getLogger("dpo_monitor.etl")


@dataclass
class RunStats:
    received: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0


class TransferProgress(TransferMeter):
    """Объём и скорость скачивания загрузки, сохраняются в meta.load_runs не чаще раза в SAVE_EVERY секунд."""

    WINDOW = 20.0  # окно текущей скорости, с
    SAVE_EVERY = 2.0

    def __init__(self, run_id: int | None = None) -> None:
        self.run_id = run_id
        self.received_bytes = 0
        self.total: int | None = None
        self.estimated = False
        self.fixed = False  # полный объём известен заранее (размеры файлов)
        self._lock = threading.Lock()
        self._samples: deque[tuple[float, int]] = deque()
        self._active = 0
        self._busy = 0.0  # время, когда шёл хотя бы один запрос
        self._busy_since = 0.0
        self._saved_at = 0.0
        self._created = time.monotonic()

    def started(self) -> None:
        with self._lock:
            if self._active == 0:
                self._busy_since = time.monotonic()
            self._active += 1

    def finished(self) -> None:
        with self._lock:
            self._active -= 1
            if self._active == 0:
                self._busy += time.monotonic() - self._busy_since
        self.save()

    def received(self, size: int) -> None:
        with self._lock:
            self.received_bytes = max(0, self.received_bytes + size)
            now = time.monotonic()
            self._samples.append((now, self.received_bytes))
            # Одна точка старше окна остаётся точкой отсчёта
            while len(self._samples) > 1 and self._samples[1][0] <= now - self.WINDOW:
                self._samples.popleft()
        self.save()

    def expected(self, size: int) -> None:
        with self._lock:
            if not (self.estimated or self.fixed):
                self.total = max(0, (self.total or 0) + size)

    def begin_files(self, total: int) -> None:
        """Полный объём – сумма размеров файлов, известная до скачивания. Счёт загруженного начинается заново,
        служебные запросы до этого (страница со ссылками) в объём не входят."""
        with self._lock:
            self.received_bytes, self.total, self.fixed, self.estimated = 0, total, True, False
            self._samples.clear()
            self._busy = 0.0
            if self._active:
                self._busy_since = time.monotonic()
        self.save(force=True)

    def local(self, size: int) -> None:
        """Прочитанная с диска часть файла (импорт файлов сборщика)."""
        with self._lock:
            self.received_bytes += size
            now = time.monotonic()
            self._samples.append((now, self.received_bytes))
            while len(self._samples) > 1 and self._samples[1][0] <= now - self.WINDOW:
                self._samples.popleft()
            if not (self.estimated or self.fixed):
                self.total = (self.total or 0) + size
        self.save()

    def estimate_total(self, size: int) -> None:
        """Оценка полного объёма для API, где размер известен только по скачанной части."""
        with self._lock:
            if self.fixed:
                return
            self.total, self.estimated = max(size, self.received_bytes), True

    def current_speed(self) -> float | None:
        """Текущая скорость, пока идут запросы, иначе средняя."""
        with self._lock:
            now = time.monotonic()
            if self._active == 0:
                return self._average(now)
            span = min(self.WINDOW, self._busy_time(now))
            if span <= 0:
                return None
            base = 0
            for moment, size in self._samples:
                if moment > now - self.WINDOW:
                    break
                base = size
            return max(0.0, (self.received_bytes - base) / span)

    def average_speed(self) -> float | None:
        with self._lock:
            return self._average(time.monotonic())

    def _busy_time(self, now: float) -> float:
        return self._busy + (now - self._busy_since if self._active else 0.0)

    def _average(self, now: float) -> float | None:
        # Без сетевых запросов (импорт с диска) – объём за всё время загрузки
        busy = self._busy_time(now) or max(now - self._created, 1e-3)
        return self.received_bytes / busy if busy > 0 and self.received_bytes else None

    def finish(self, complete: bool = True) -> None:
        """Скачивание закончено, скорость – средняя. У завершённой загрузки полный объём – фактически скачанный,
        у прерванной остаётся известный или оценённый."""
        with self._lock:
            if complete and (self.total is None or self.estimated):
                self.total, self.estimated = (self.received_bytes or None), False
        self.save(force=True, final=True)

    def save(self, force: bool = False, final: bool = False) -> None:
        if self.run_id is None:
            return
        now = time.monotonic()
        with self._lock:
            if not force and now - self._saved_at < self.SAVE_EVERY:
                return
            self._saved_at = now
            received, total, estimated = self.received_bytes, self.total, self.estimated
        speed = self.average_speed() if final else self.current_speed()
        try:
            with connection("etl") as conn:
                conn.execute(
                    """update meta.load_runs set bytes_received = %s, bytes_total = %s, bytes_total_estimated = %s,
                              speed_bps = %s where id = %s""", (received, total, estimated, speed, self.run_id))
        except Exception:  # учёт объёма не должен ронять загрузку
            log.exception("Не удалось сохранить объём загрузки #%s", self.run_id)


class RunCancelled(Exception):
    """Загрузка отменена пользователем."""


class RunParamsError(Exception):
    """Загрузку нельзя выполнить с такими параметрами. Текст показывается пользователю."""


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
    # Счётчики записей уже зафиксированы в журнале вместе с данными (загрузка частями)
    checkpointed: bool = False

    def __post_init__(self) -> None:
        self.progress = TransferProgress(self.run_id)
        self.http = HttpClient(self.log, before_request=self.check_cancelled, meter=self.progress)

    def use_ca_bundle(self, path) -> None:
        """Доверять только своему набору корневых сертификатов (источник с ведомственным УЦ)."""
        self.http.close()
        self.http = HttpClient(self.log, before_request=self.check_cancelled, ca_bundle=path, meter=self.progress)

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

    def checkpoint(self, conn) -> None:
        """Счётчики записей в журнал в транзакции записи данных. Если загрузка частями прервётся,
        в журнале останутся числа по зафиксированным частям, а не нули."""
        s = self.stats
        conn.execute(
            """update meta.load_runs set records_received = %s, records_inserted = %s, records_updated = %s,
                      records_unchanged = %s, records_rejected = %s where id = %s""",
            (s.received, s.inserted, s.updated, s.unchanged, s.rejected, self.run_id))
        self.checkpointed = True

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
    notes: str = ""  # подробности для подсказки «?» в таблице источников
    access_method: str
    data_format: str
    update_frequency: str
    default_schedule: str | None = None  # cron из пяти полей
    # Какие проверки качества зависят от источника: vacancies, pk или light (актуальность, ставка, рынок труда)
    quality_scope: str = "light"
    # Хватает ли после загрузки лёгких витрин mart.refresh_reference
    light_marts: bool = True

    def validate_params(self, params: dict) -> None:
        """Проверка параметров ручного запуска до постановки в очередь, при ошибке RunParamsError."""

    @abstractmethod
    def run(self, ctx: RunContext) -> None:
        """Загрузка. Метка сдвигается через ctx.set_watermark в транзакции записи,
        при недоступности источника – SourceUnavailable.
        """
