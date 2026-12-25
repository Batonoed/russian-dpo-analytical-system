"""Исполнитель загрузок. Очередь запусков, фоновые потоки, фиксация результата."""
from __future__ import annotations

import logging
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg.types.json import Jsonb

from dpo_monitor import paths
from dpo_monitor.settings import get_settings
from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunCancelled, RunContext, RunParamsError, Source
from dpo_monitor.etl.failures import classify
from dpo_monitor.etl.http import SourceUnavailable
from dpo_monitor.etl.pk_catalog import catalog_outdated

log = logging.getLogger("dpo_monitor.etl")
INTERRUPTED = "Прервано остановкой системы"


class RunAlreadyActive(Exception):
    pass


_quality_lock = threading.Lock()


def run_quality_and_marts(load_run_id: int | None = None, user_id: int | None = None, role: str = "etl",
                          scope: str = "all", light: bool = False) -> dict:
    """Проверки качества и пересчёт витрин отдельными транзакциями, итоги проверок сохраняются и при сбое витрин.
    scope – область проверок (Source.quality_scope), light – только лёгкие витрины."""
    with _quality_lock:
        with connection(role) as conn:
            if user_id is not None:
                conn.execute("select set_config('dpo.user_id', %s, true)", (str(user_id),))
            conn.execute("select set_config('dpo.quality_scope', %s, true)", (scope,))
            conn.execute("call meta.run_quality_checks(%s, %s)", (load_run_id, user_id))
            summary = conn.execute(
                """select id, rules_checked, rules_failed, new_quarantine, resolved_quarantine,
                          extract(epoch from (finished_at - started_at))::float8 as duration_sec
                     from meta.quality_runs order by id desc limit 1""").fetchone()
        with connection("etl") as conn:
            if light:
                started = time.monotonic()
                conn.execute("call mart.refresh_reference()")
                conn.execute("""insert into meta.mart_refreshes (started_at, finished_at, duration_ms)
                                values (now(), clock_timestamp(), %s)""", (round((time.monotonic() - started) * 1000),))
            else:
                conn.execute("call mart.refresh_all()")
    return summary


def derived_plan(source: Source, changed: bool, behind: bool) -> tuple[str, bool]:
    """Что пересчитать после загрузки: область проверок и достаточно ли лёгких витрин.

    Загрузка без новых и изменённых записей витрин не меняет, кроме вакансий: они сдвигают последний полный день.
    behind – прошлая загрузка или решение методиста ещё не попали в витрины, тогда пересчитывается всё."""
    if behind:
        return "all", False
    if source.light_marts or not (changed or source.quality_scope == "vacancies"):
        return "light", True
    return source.quality_scope, False


class MartsRefresher:
    """Пересчёт витрин после решений методиста. Решения идут одно за другим, пересчёт занимает минуты, поэтому
    он выполняется в фоне один раз для всей серии, через DELAY секунд после последнего решения."""

    DELAY = 20.0

    def __init__(self, refresh=None) -> None:
        self._refresh = refresh or self._refresh_marts
        self._lock = threading.Lock()
        self._due: float | None = None
        self._thread: threading.Thread | None = None

    @staticmethod
    def _refresh_marts() -> None:
        with _quality_lock, connection("etl") as conn:
            conn.execute("call mart.refresh_all()")

    def request(self) -> None:
        with self._lock:
            self._due = time.monotonic() + self.DELAY
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="marts", daemon=True)
                self._thread.start()

    @property
    def pending(self) -> bool:
        with self._lock:
            return self._thread is not None

    def _work(self) -> None:
        while True:
            with self._lock:
                left = self._due - time.monotonic() if self._due is not None else None
                if left is None:
                    self._thread = None
                    return
                if left <= 0:
                    self._due = None  # решения, принятые во время пересчёта, вызовут ещё один
            if left > 0:
                time.sleep(min(left, 1.0))
                continue
            try:
                self._refresh()
                log.info("Витрины пересчитаны после решений по карантину")
            except Exception:  # noqa: BLE001 – при следующем запуске витрины догонит stale_derived
                log.exception("Витрины не пересчитаны после решений по карантину")


marts_refresher = MartsRefresher()


class Runner:
    def __init__(self, sources: list[Source], max_workers: int = 2) -> None:
        self.sources = {source.code: source for source in sources}
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="etl")
        self._active: dict[int, RunContext] = {}
        self._lock = threading.Lock()
        self._marts_lock = threading.Lock()

    def shutdown(self, marts_grace_sec: float = 30) -> None:
        """Остановка программы. Загрузки отменяются, начатому пересчёту витрин даётся время завершиться."""
        with self._lock:
            for ctx in self._active.values():
                ctx.cancel_event.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
        if self._marts_lock.acquire(timeout=marts_grace_sec):
            self._marts_lock.release()
        else:
            log.warning("Пересчёт витрин не завершился за %s с, он будет выполнен при следующем запуске", marts_grace_sec)

    def cancel(self, run_id: int, user_id: int) -> bool:
        """Отмена от имени инженера. Загрузчик останавливается в ближайшей точке проверки."""
        with connection("engineer") as conn:
            row = conn.execute(
                """update meta.load_runs set status = 'cancelled', error_message = 'Отменено пользователем'
                    where id = %s and status in ('queued', 'running') returning id""", (run_id,)).fetchone()
        if not row:
            return False
        with self._lock:
            ctx = self._active.get(run_id)
        if ctx:
            ctx.cancel_event.set()
        return True

    def _run_forecast(self, ctx: RunContext) -> None:
        """Пересчёт прогноза после загрузки вакансий, его сбой не отменяет загрузку."""
        from dpo_monitor.forecast.service import ForecastAlreadyRunning, run_forecast

        ctx.info("Пересчёт прогноза")
        try:
            summary = run_forecast("after_load", load_run_id=ctx.run_id, progress=ctx.info)
            if summary["status"] != "success":
                ctx.warning(f"Прогноз не рассчитан. {summary['message']}")
        except ForecastAlreadyRunning:
            ctx.warning("Прогноз уже рассчитывается – пересчёт после этой загрузки пропущен")
        except Exception as exc:  # noqa: BLE001
            ctx.log("ERROR", f"Прогноз не рассчитан. {type(exc).__name__} – {exc}")

    def _run_labour_forecast(self, ctx: RunContext) -> None:
        """Пересчёт месячного прогноза после загрузки Росстата."""
        from dpo_monitor.forecast.labour import run_labour_forecast
        from dpo_monitor.forecast.service import ForecastAlreadyRunning

        ctx.info("Пересчёт прогноза по показателям рынка труда")
        try:
            for summary in run_labour_forecast("after_load", load_run_id=ctx.run_id, progress=ctx.info):
                if summary["status"] != "success":
                    ctx.warning(f"{summary.get('target')} – прогноз не рассчитан. {summary['message']}")
        except ForecastAlreadyRunning:
            ctx.warning("Прогноз уже рассчитывается – пересчёт после этой загрузки пропущен")
        except Exception as exc:  # noqa: BLE001
            ctx.log("ERROR", f"Прогноз рынка труда не рассчитан. {type(exc).__name__} – {exc}")

    @staticmethod
    def _derived_behind(run_id: int) -> bool:
        """Есть ли прошлая загрузка или решение по карантину, после которых витрины не пересчитывались."""
        with connection("etl") as conn:
            return conn.execute(
                """with done as (select coalesce(max(started_at), '-infinity') as at from meta.mart_refreshes)
                   select exists (select 1 from meta.load_runs r, done where r.id <> %s
                                    and r.status in ('success', 'partial') and r.finished_at > done.at)
                       or exists (select 1 from meta.quarantine q, done where q.decision_at > done.at) as behind""",
                (run_id,)).fetchone()["behind"]

    def _refresh_marts(self, ctx: RunContext, source: Source) -> None:
        """Проверки качества, затем пересчёт витрин, так как витрины учитывают карантин."""
        started = time.monotonic()
        # Повторный разбор мог изменить правила проверок, хотя значения остались прежними
        reparsed = any(ctx.params.get(flag) for flag in ("force", "reparse", "cells_only"))
        changed = bool(ctx.derived_changed or reparsed or ctx.stats.inserted or ctx.stats.updated)
        try:
            with self._marts_lock:
                scope, light = derived_plan(source, changed, self._derived_behind(ctx.run_id))
                summary = run_quality_and_marts(load_run_id=ctx.run_id, scope=scope, light=light)
            ctx.info(f"Проверки качества выполнены, правил {summary['rules_checked']}, с нарушениями {summary['rules_failed']}, "
                     f"новых случаев в карантине {summary['new_quarantine']}, устранено {summary['resolved_quarantine']}")
            ctx.info(f"Витрины обновлены, проверки и пересчёт заняли {time.monotonic() - started:.1f} с")
        except Exception as exc:  # noqa: BLE001 – сбой не отменяет успешную загрузку
            ctx.log("ERROR", f"Проверки качества или витрины не выполнены. {type(exc).__name__} – {exc}")

    @staticmethod
    def refresh_ops() -> None:
        """Операционные витрины (свежесть, статус загрузок) сразу после окончания загрузки."""
        try:
            with connection("etl") as conn:
                conn.execute("call mart.refresh_ops()")
        except Exception:  # noqa: BLE001
            log.exception("Операционные витрины не обновлены")

    def sync_sources(self) -> None:
        """Регистрирует загрузчики в meta.sources, не меняя настройки инженера."""
        with connection("etl") as conn:
            for s in self.sources.values():
                conn.execute(
                    """insert into meta.sources (code, name, description, access_method, data_format, update_frequency, schedule_cron)
                       values (%s, %s, %s, %s, %s, %s, %s)
                       on conflict (code) do update set name = excluded.name, description = excluded.description,
                           access_method = excluded.access_method, data_format = excluded.data_format,
                           update_frequency = excluded.update_frequency""",
                    (s.code, s.name, s.description, s.access_method, s.data_format, s.update_frequency, s.default_schedule),
                )

    def after_upgrade(self, applied_scripts: list[str]) -> None:
        """После обновления программы пересчитывает признаки вакансий (сменился словарь) или витрины (новые скрипты БД)."""
        from dpo_monitor.etl.vacancy_rules import RULES_VERSION

        # Своды 1-ПК без разметки ячеек и справочника показателей дополняются по сохранённым архивам,
        # при смене правил сопоставления соответствие пересобирается
        try:
            with connection("etl") as conn:
                incomplete = conn.execute(
                    """select count(*) as n from core.form_versions v
                        where not exists (select 1 from core.form_cells c where c.version_id = v.id)
                           or not exists (select 1 from core.pk_indicator_cells m where m.version_id = v.id)""").fetchone()["n"]
                incomplete += catalog_outdated(conn)
            if incomplete:
                log.info("Реестр ячеек и справочник показателей 1-ПК неполны (версий бланка %s), дополнение поставлено в очередь",
                         incomplete)
                self.queue("minobr_1pk", "schedule", role="etl", params={"cells_only": True})
        except RunAlreadyActive:
            log.info("Загрузка сводов 1-ПК уже в очереди – справочник показателей дополнится в её начале")
        except Exception:  # noqa: BLE001
            log.exception("Дополнение справочника показателей 1-ПК не запущено")

        try:
            with connection("etl") as conn:
                has_vacancies = conn.execute("select exists (select 1 from stg.trudvsem_vacancies) as e").fetchone()["e"]
                row = conn.execute("select version from meta.classifier_versions where code = 'vacancy_rules'").fetchone()
            if has_vacancies and (row is None or row["version"] != RULES_VERSION):
                log.info("Словарь признаков вакансий обновлён до версии %s, пересчёт признаков поставлен в очередь", RULES_VERSION)
                self.queue("trudvsem_vacancies", "schedule", role="etl", params={"reclassify": True})
                return
        except RunAlreadyActive:
            log.info("Загрузка вакансий уже выполняется – признаки пересчитаются в её начале")
            return
        except Exception:  # noqa: BLE001 – запуск не зависит от фоновых пересчётов
            log.exception("Пересчёт после обновления не запущен")
        self._executor.submit(self._catch_up_derived, bool(applied_scripts))

    def stale_derived(self) -> dict:
        """Устарели ли витрины и прогнозы относительно последних загрузок (например, после закрытия программы)."""
        with connection("etl") as conn:
            row = conn.execute(
                """select (select max(finished_at) from meta.load_runs where status in ('success', 'partial')) as last_load,
                          (select max(started_at) from meta.mart_refreshes) as last_refresh,
                          (select max(decision_at) from meta.quarantine) as last_decision,
                          (select max(finished_at) from meta.load_runs where status in ('success', 'partial')
                              and source_code = 'trudvsem_vacancies') as last_vacancies,
                          (select max(id) from meta.load_runs where status in ('success', 'partial')
                              and source_code = 'trudvsem_vacancies') as vacancies_run,
                          (select max(started_at) from meta.forecast_runs where target = 'new_dpo_vacancies'
                              and status in ('success', 'insufficient_data')) as last_vacancy_forecast,
                          (select max(finished_at) from meta.load_runs where status in ('success', 'partial')
                              and source_code = 'rosstat_labour') as last_labour,
                          (select max(id) from meta.load_runs where status in ('success', 'partial')
                              and source_code = 'rosstat_labour') as labour_run,
                          (select max(started_at) from meta.forecast_runs where target <> 'new_dpo_vacancies'
                              and status in ('success', 'insufficient_data')) as last_labour_forecast""").fetchone()
        later = lambda a, b: a is not None and (b is None or a > b)  # noqa: E731
        return {"marts": later(row["last_load"], row["last_refresh"]) or later(row["last_decision"], row["last_refresh"]),
                "vacancy_forecast": later(row["last_vacancies"], row["last_vacancy_forecast"]),
                "labour_forecast": later(row["last_labour"], row["last_labour_forecast"]),
                "vacancies_run": row["vacancies_run"], "labour_run": row["labour_run"]}

    def _catch_up_derived(self, force_marts: bool = False) -> None:
        """Досчитывает при запуске устаревшие витрины и прогнозы."""
        from dpo_monitor.forecast.labour import run_labour_forecast
        from dpo_monitor.forecast.service import ForecastAlreadyRunning, run_forecast

        settings = get_settings()
        try:
            stale = self.stale_derived()
            # Поставленные при запуске загрузки сами пересчитают витрины и прогноз
            with connection("etl") as conn:
                active = {r["source_code"] for r in conn.execute(
                    "select distinct source_code from meta.load_runs where status in ('queued', 'running')").fetchall()}
        except Exception:  # noqa: BLE001
            log.exception("Проверка актуальности витрин и прогноза не выполнена")
            return
        if active:
            stale["marts"] = force_marts = False
            stale["vacancy_forecast"] &= "trudvsem_vacancies" not in active
            stale["labour_forecast"] &= "rosstat_labour" not in active
        if force_marts or stale["marts"]:
            try:
                with self._marts_lock:
                    run_quality_and_marts()
                log.info("Витрины пересчитаны при запуске (%s)",
                         "после обновления программы" if force_marts else "после загрузки они не пересчитывались")
            except Exception:  # noqa: BLE001
                log.exception("Витрины при запуске не пересчитаны")
        try:
            if stale["vacancy_forecast"] and settings.forecast.run_after_load:
                log.info("Прогноз вакансий не пересчитывался после последней загрузки, пересчёт")
                run_forecast("after_load", load_run_id=stale["vacancies_run"])
            if stale["labour_forecast"] and settings.labour_forecast.run_after_load:
                log.info("Прогноз рынка труда не пересчитывался после последней загрузки, пересчёт")
                for _ in run_labour_forecast("after_load", load_run_id=stale["labour_run"]):
                    pass
        except ForecastAlreadyRunning:
            log.info("Прогноз уже рассчитывается, досчёт при запуске не нужен")
        except Exception:  # noqa: BLE001
            log.exception("Прогноз при запуске не пересчитан")

    def recover_interrupted(self) -> None:
        """Прерванные остановкой загрузки отмечаются отменёнными (не сбой источника), недописанные файлы удаляются."""
        with connection("etl") as conn:
            # Окончание – последняя запись журнала загрузки, а не момент нового запуска программы
            rows = conn.execute(
                """update meta.load_runs r set status = 'cancelled', error_message = %s,
                          finished_at = coalesce(greatest(r.started_at,
                                                          (select max(l.logged_at) from meta.run_log l where l.run_id = r.id)),
                                                 now())
                    where r.status in ('queued', 'running') returning r.id""", (INTERRUPTED,)).fetchall()
        if rows:
            log.warning("Прерванные остановкой системы загрузки отмечены отменёнными (%s)", [r["id"] for r in rows])
            self.refresh_ops()
        # Иначе расчёт навсегда остался бы «выполняется» и блокировал кнопку пересчёта
        with connection("etl") as conn:
            forecasts = conn.execute(
                """update meta.forecast_runs set status = 'failed', finished_at = now(), message = %s
                    where status = 'running' returning id""", (INTERRUPTED,)).fetchall()
        if forecasts:
            log.warning("Прерванные остановкой системы расчёты прогноза отмечены (%s)", [r["id"] for r in forecasts])
        files_root = paths.runtime_root() / "files"
        if files_root.exists():
            for part in files_root.rglob("*.part"):
                size = part.stat().st_size
                part.unlink(missing_ok=True)
                log.info("Удалён недописанный файл %s (%.1f МБ)", part.name, size / 1_048_576)

    def queue(self, source_code: str, trigger_type: str, *, role: str, user_id: int | None = None,
              params: dict | None = None) -> int:
        """Ставит загрузку в очередь от имени роли (engineer – вручную, etl – по расписанию)."""
        if source_code not in self.sources:
            raise KeyError(source_code)
        try:
            with connection(role) as conn:
                run_id = conn.execute(
                    """insert into meta.load_runs (source_code, trigger_type, requested_by, params)
                       values (%s, %s, %s, %s) returning id""",
                    (source_code, trigger_type, user_id, Jsonb(params or {})),
                ).fetchone()["id"]
        except psycopg.errors.UniqueViolation as exc:
            raise RunAlreadyActive(source_code) from exc
        self._executor.submit(self._execute, run_id)
        return run_id

    def _execute(self, run_id: int) -> None:
        try:
            self._execute_run(run_id)
        except Exception:  # noqa: BLE001 – сбой инфраструктуры, например БД недоступна
            log.exception("Сбой выполнения загрузки #%s", run_id)
            try:
                with connection("etl") as conn:
                    conn.execute("""update meta.load_runs set status = 'failed', error_message = 'Сбой исполнителя загрузок',
                                           error_kind = 'internal'
                                     where id = %s and status in ('queued', 'running')""", (run_id,))
            except Exception:  # noqa: BLE001
                log.exception("Не удалось отметить загрузку #%s как неуспешную", run_id)
            self.refresh_ops()

    def _execute_run(self, run_id: int) -> None:
        with connection("etl") as conn:
            row = conn.execute("select source_code, params from meta.load_runs where id = %s", (run_id,)).fetchone()
            watermark = conn.execute("select value from meta.watermarks where source_code = %s",
                                     (row["source_code"],)).fetchone()
            started = conn.execute(
                "update meta.load_runs set status = 'running', watermark_before = %s where id = %s and status = 'queued' returning id",
                (watermark["value"] if watermark else None, run_id)).fetchone()
        if not started:
            log.info("Загрузка #%s отменена до начала выполнения", run_id)
            self.refresh_ops()
            return
        source = self.sources[row["source_code"]]
        ctx = RunContext(run_id=run_id, source_code=source.code, params=row["params"])
        with self._lock:
            self._active[run_id] = ctx
        ctx.info(f"Загрузка начата, источник {source.name}")
        status, error, kind = "success", None, None
        try:
            source.run(ctx)
            if ctx.stats.rejected:
                status = "partial"
                ctx.warning(f"Отклонено записей {ctx.stats.rejected}")
        except RunCancelled:
            status, error = "cancelled", "Отменено пользователем"
            ctx.warning("Загрузка отменена, незавершённая запись данных откатана")
        except SourceUnavailable as exc:
            status, error, kind = "failed", str(exc), exc.kind
            ctx.log("ERROR", error)
        except RunParamsError as exc:
            status, error, kind = "failed", str(exc), "params"
            ctx.log("ERROR", error)
        except Exception as exc:  # noqa: BLE001
            status, error, kind = "failed", f"{type(exc).__name__} – {exc}", classify(exc)
            ctx.log("ERROR", f"{error}\n{traceback.format_exc(limit=8)}")
        finally:
            ctx.http.close()
            ctx.progress.finish(complete=status in ("success", "partial"))
            with self._lock:
                self._active.pop(run_id, None)
        s = ctx.stats
        with connection("etl") as conn:
            conn.execute("update meta.load_runs set watermark_after = coalesce(%s, watermark_before) where id = %s",
                         (ctx.watermark_after, run_id))
            # У неудачной загрузки частями в памяти есть и откаченная часть, в журнале уже верные числа
            if status in ("success", "partial") or not ctx.checkpointed:
                conn.execute(
                    """update meta.load_runs set records_received = %s, records_inserted = %s, records_updated = %s,
                              records_unchanged = %s, records_rejected = %s where id = %s""",
                    (s.received, s.inserted, s.updated, s.unchanged, s.rejected, run_id))
            # Состояние не меняется, если пользователь уже отменил запуск
            conn.execute("""update meta.load_runs set status = %s, error_message = %s, error_kind = %s
                             where id = %s and status = 'running'""", (status, error, kind, run_id))
        # Свежесть и статус на операционном дашборде – сразу, не дожидаясь проверок качества и витрин
        self.refresh_ops()
        if status in ("success", "partial") or ctx.derived_changed:
            self._refresh_marts(ctx, source)
            if source.code == "trudvsem_vacancies" and get_settings().forecast.run_after_load:
                self._run_forecast(ctx)
            if source.code == "rosstat_labour" and get_settings().labour_forecast.run_after_load:
                self._run_labour_forecast(ctx)
        status_title = {"success": "успешно", "partial": "с отклонениями", "failed": "ошибка", "cancelled": "отменена"}[status]
        ctx.info(f"Загрузка завершена ({status_title}), получено {s.received}, добавлено {s.inserted}, "
                 f"изменено {s.updated}, без изменений {s.unchanged}, отклонено {s.rejected}, запросов {ctx.http.requests}")
