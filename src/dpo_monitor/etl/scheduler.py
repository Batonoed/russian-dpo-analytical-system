"""Планировщик загрузок по cron из meta.sources.

При запуске программы догоняет пропущенные загрузки (по одной на источник) и импортирует
новые файлы внешнего сборщика, затем проверяет папку сборщика периодически. Плановая загрузка,
завершившаяся ошибкой, повторяется через load_retry.after_hours часов, подряд не больше load_retry.max_retries раз.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from tzlocal import get_localzone

from dpo_monitor.db.pool import connection
from dpo_monitor.etl.failures import KINDS, MSK, engineer_message, kind_of, retry_plan
from dpo_monitor.etl.runner import RunAlreadyActive, Runner
from dpo_monitor.etl.sources.trudvsem import collector_files
from dpo_monitor.settings import get_settings

log = logging.getLogger("dpo_monitor.etl")

COLLECTOR_SOURCE = "trudvsem_vacancies"
COLLECTOR_JOB = "collector_check"
# Сборщик работает раз в сутки. Без успешного сбора дольше этого срока новые вакансии уже теряются
COLLECTOR_SILENCE_HOURS = 36
RETRY_JOB = "retry_failed"
RETRY_CHECK_MINUTES = 30
BACKUP_JOB = "auto_backup"


def system_timezone() -> tzinfo:
    """Часовой пояс компьютера. База поясов расходится с Windows для Астаны и Бишкека (UTC+5 и UTC+6), и расписание
    сдвигалось на час. При расхождении берётся смещение системных часов."""
    local, here = get_localzone(), datetime.now().astimezone()
    return local if here.astimezone(local).utcoffset() == here.utcoffset() else here.tzinfo


WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _weekdays(field: str) -> str:
    """Дни недели cron названиями. В cron 1 – понедельник, 0 и 7 – воскресенье, APScheduler считает с понедельника
    как с нуля, поэтому «1-5» означало вторник–субботу."""
    if field == "*" or not field[0].isdigit() and not field.startswith("*/"):
        return field
    days: list[int] = []
    for item in field.split(","):
        body, _, step = item.partition("/")
        first, _, last = ("0", "-", "6") if body == "*" else body.partition("-")
        first, last = int(first), int(last or first)
        if not 0 <= first <= last <= 7 or step and int(step) < 1:
            raise ValueError("День недели – число от 0 до 7, 1 – понедельник, 0 и 7 – воскресенье")
        days += range(first, last + 1, int(step or 1))
    return ",".join(dict.fromkeys(WEEKDAYS[day % 7] for day in days))


def parse_cron(expression: str) -> CronTrigger:
    """Проверяет cron из пяти полей, при ошибке – ValueError."""
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("Расписание задаётся 5 полями (минута, час, день, месяц, день недели)")
    return CronTrigger.from_crontab(" ".join([*fields[:4], _weekdays(fields[4])]), timezone=system_timezone())


def missed_run(expression: str, last_attempt: datetime | None, now: datetime) -> datetime | None:
    """Наступило ли время по расписанию после последней попытки. Источник без загрузок не догоняется."""
    if last_attempt is None:
        return None
    trigger = parse_cron(expression)
    due = trigger.get_next_fire_time(None, last_attempt.astimezone(trigger.timezone))
    return due if due is not None and due <= now else None


def upload_year(code: str, kind: str | None, params: dict | None) -> int | None:
    """Год свода 1-ПК, который инженер может загрузить из файла после сбоя «данные не доступны»."""
    if code != "minobr_1pk" or kind != "blocked" or not params:
        return None
    years = params.get("years") if isinstance(params.get("years"), list) else None
    return params.get("failed_year") or (years[0] if years else None)


def retry_due(runs: list[dict], now: datetime, after_hours: int, max_retries: int) -> tuple[datetime, int] | None:
    """Пора ли повторить плановую загрузку после ошибки (правила в failures.retry_plan).
    Возвращает время повтора и его номер."""
    plan = retry_plan(runs, after_hours, max_retries)
    if plan and plan["mode"] == "retry" and plan["at"] <= now:
        return plan["at"], plan["attempt"]
    return None


def collector_notice(runs: list[dict], now: datetime) -> dict | None:
    """Сообщение инженеру о сборщике. Портал отдаёт только открытые вакансии: чем дольше нет сбора изменений,
    тем больше вакансий успевает закрыться незамеченными. Полный срез собирается частями, его пауза не сбой."""
    def moment(run: dict, key: str) -> datetime | None:
        try:
            return datetime.fromisoformat(str(run.get(key)).replace("Z", "+00:00"))
        except ValueError:
            return None

    changes = [r for r in runs if r.get("mode") in ("incremental", "full")]
    if not changes:
        return None
    # Прежний сборщик в день полного среза изменений не собирал, законченный срез их заменяет
    done = [r for r in changes if r.get("status") in ("success", "partial") and moment(r, "finished_at")]
    last_done = max((moment(r, "finished_at") for r in done), default=None)
    since = f"с {last_done.astimezone(MSK):%d.%m.%Y %H:%M} МСК" if last_done else "ни разу"
    if last_done is None or now - last_done > timedelta(hours=COLLECTOR_SILENCE_HOURS):
        return {"level": "error", "text": f"Новые вакансии не собирались {since}. Вакансии, которые успели закрыться "
                                          "за это время, получить уже нельзя. Проверьте задание Планировщика и журнал сборщика"}
    last = changes[-1]
    if last.get("status") == "failed":
        when = moment(last, "started_at")
        return {"level": "warning", "text": f"Сбор {when.astimezone(MSK):%d.%m.%Y %H:%M} МСК не удался "
                                            f"({last.get('error')}). Следующий запуск продолжит с места остановки"}
    return None


def collector_running(directory: Path, now: datetime) -> dict | None:
    """Сбор, который идёт сейчас. Работающий сборщик держит занятым байт 1024 файла collector.lock (класс Lock сборщика),
    чтение занятого байта Windows запрещает. Сама проверка ничего не занимает и запуску сборщика не мешает."""
    try:
        handle = os.open(directory / "collector.lock", os.O_RDONLY)
    except OSError:
        return None
    try:
        os.lseek(handle, 1024, os.SEEK_SET)
        os.read(handle, 1)
        return None
    except PermissionError:
        pass
    finally:
        os.close(handle)
    try:
        entry = json.loads((directory / "state.json").read_text(encoding="utf-8")).get("running")
        started = datetime.fromisoformat(entry["started_at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    # Имя части хранит число записей: w_<начало>_<конец>_<записей>_<скачано>.jsonl.gz
    parts = [p.name.split("_") for p in (directory / "pending" / str(entry.get("mode"))).glob("w_*.jsonl.gz")]
    records = [int(p[3]) for p in parts if len(p) == 5 and p[3].isdigit()]
    return {**entry, "status": "running", "records": sum(records), "windows": len(records),
            "duration_sec": round((now - started).total_seconds(), 1)}


def new_collector_files(directory: Path, imported_names: set[str], since: datetime | None) -> list[Path]:
    """Готовые неимпортированные файлы сборщика. Файл считается новым, если его имени нет среди
    импортированных и он изменён после начала последнего успешного импорта (так отсекаются дубликаты).
    """
    files = []
    for path in collector_files(directory):
        if path.name in imported_names:
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        if since is None or modified > since:
            files.append(path)
    return files


class Scheduler:
    def __init__(self, runner: Runner) -> None:
        self.runner = runner
        self._scheduler = BackgroundScheduler(timezone=system_timezone(),
                                              job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600})

    def start(self) -> None:
        self._scheduler.start()
        self.reload()

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    def reload(self) -> None:
        self._scheduler.remove_all_jobs()
        with connection("etl") as conn:
            rows = conn.execute("select code, schedule_cron from meta.sources where is_enabled and schedule_cron is not null").fetchall()
        for row in rows:
            if row["code"] not in self.runner.sources:
                continue
            try:
                trigger = parse_cron(row["schedule_cron"])
            except ValueError as exc:
                log.error("Неверное расписание источника %s. %s", row["code"], exc)
                continue
            self._scheduler.add_job(self._run, trigger, args=[row["code"]], id=row["code"])
        collector = get_settings().collector
        if collector.enabled:
            self._scheduler.add_job(self.check_collector, IntervalTrigger(minutes=collector.check_interval_minutes),
                                    id=COLLECTOR_JOB)
        if get_settings().load_retry.enabled:
            self._scheduler.add_job(self.retry_failed, IntervalTrigger(minutes=RETRY_CHECK_MINUTES), id=RETRY_JOB)
        self._scheduler.add_job(self.auto_backup, IntervalTrigger(hours=1), id=BACKUP_JOB)
        log.info("Расписание загрузок обновлено (%s)", ", ".join(r["code"] for r in rows) or "нет заданий")

    def auto_check(self, code: str) -> str | None:
        """Описание автопроверки для вкладки «ETL-конвейер»."""
        collector = get_settings().collector
        if code != COLLECTOR_SOURCE or not collector.enabled:
            return None
        try:
            directory = self.collector_directory()
        except Exception:  # noqa: BLE001
            directory = None
        if directory is None:
            return "автоимпорт папки сборщика, но папка не задана. Выполните импорт с параметром import_dir один раз"
        return f"автоимпорт папки сборщика при запуске и каждые {collector.check_interval_minutes} мин"

    def next_run(self, code: str) -> datetime | None:
        job = self._scheduler.get_job(code) or (self._scheduler.get_job(COLLECTOR_JOB) if code == COLLECTOR_SOURCE else None)
        return job.next_run_time if job else None

    def _run(self, code: str, reason: str = "по расписанию", params: dict | None = None) -> None:
        try:
            run_id = self.runner.queue(code, "schedule", role="etl", params=params)
            log.info("Загрузка %s %s поставлена в очередь (#%s)", code, reason, run_id)
        except RunAlreadyActive:
            log.warning("Загрузка %s %s пропущена, предыдущая ещё выполняется", code, reason)

    def check_on_startup(self) -> None:
        """Сначала папка сборщика (импорт пересчитает признаки при смене словаря), затем пропущенные запуски."""
        try:
            self.check_collector()
        except Exception:  # noqa: BLE001
            log.exception("Проверка папки сборщика не выполнена")
        try:
            self.catch_up()
        except Exception:  # noqa: BLE001
            log.exception("Проверка пропущенных загрузок не выполнена")
        try:
            self.retry_failed()
        except Exception:  # noqa: BLE001
            log.exception("Проверка загрузок с ошибкой не выполнена")

    @staticmethod
    def auto_backup() -> None:
        """Копия базы по расписанию администратора. Во время загрузки откладывается до следующей проверки."""
        from dpo_monitor import backup

        with connection("etl") as conn:
            active = conn.execute("select exists (select 1 from meta.load_runs where status = 'running') as e").fetchone()["e"]
        if not active and backup.check_auto():
            log.info("Снимается резервная копия по расписанию")

    @staticmethod
    def _history(codes: list[str], limit: int) -> dict[str, list[dict]]:
        with connection("etl") as conn:
            return {code: conn.execute(
                """select id, status, trigger_type, finished_at, error_kind, error_message, params from meta.load_runs
                    where source_code = %s and status <> 'cancelled' order by queued_at desc limit %s""",
                (code, limit)).fetchall() for code in codes}

    def retry_failed(self) -> None:
        retry = get_settings().load_retry
        if not retry.enabled:
            return
        now = datetime.now(timezone.utc)
        with connection("etl") as conn:
            codes = [r["code"] for r in conn.execute(
                "select code from meta.sources where is_enabled and schedule_cron is not null order by code")]
        for code, runs in self._history(codes, retry.max_retries + 1).items():
            if code not in self.runner.sources:
                continue
            due = retry_due(runs, now, retry.after_hours, retry.max_retries)
            if due:
                self._run(code, f"повтор после ошибки ({due[1]} из {retry.max_retries}) –")

    def failure_notices(self) -> dict[str, dict]:
        """Источники, последняя загрузка которых завершилась ошибкой: вид сбоя, план повтора и сообщение инженеру."""
        retry = get_settings().load_retry
        with connection("etl") as conn:
            names = {r["code"]: r["name"] for r in conn.execute("select code, name from meta.sources where is_enabled")}
            loaded_years = {r["year"] for r in conn.execute("select distinct year from core.form_submissions")}
        notices = {}
        for code, runs in self._history(list(names), retry.max_retries + 1).items():
            plan = retry_plan(runs, retry.after_hours, retry.max_retries)
            if plan is None:
                continue
            if not retry.enabled and plan["mode"] == "retry":
                plan = {"mode": "off"}
            last = runs[0]
            kind = kind_of(last)
            year = upload_year(code, kind, last.get("params"))
            # Повторная проверка уже загруженного свода ничего не меняет, это не сбой, требующий вмешательства
            known = year in loaded_years
            notices[code] = {
                "run_id": last["id"], "kind": kind, "title": KINDS[kind]["title"], "action": KINDS[kind]["action"],
                "error": last["error_message"], "finished_at": last["finished_at"], "retry_mode": plan["mode"],
                "retry_at": plan.get("at"), "retry_attempt": plan.get("attempt"), "retry_max": plan.get("max"),
                "level": "info" if known else "warning" if plan["mode"] == "retry" else "error",
                "message": f"Свод 1-ПК за {year} г. загружен раньше и действует. Проверить, не обновился ли он, не удалось, "
                           "сайт закрыл доступ к файлу." if known else engineer_message(kind, plan, year),
                "upload_year": None if known else year,
            }
        return notices

    def catch_up(self) -> None:
        now = datetime.now(timezone.utc)
        with connection("etl") as conn:
            rows = conn.execute(
                """select s.code, s.schedule_cron,
                          (select max(r.queued_at) from meta.load_runs r
                            where r.source_code = s.code and r.status <> 'cancelled') as last_attempt
                     from meta.sources s where s.is_enabled and s.schedule_cron is not null order by s.code""").fetchall()
        for row in rows:
            if row["code"] not in self.runner.sources:
                continue
            try:
                due = missed_run(row["schedule_cron"], row["last_attempt"], now)
            except ValueError:
                continue
            if due:
                self._run(row["code"], f"пропущена в {due:%d.%m.%Y %H:%M} (программа не работала) –")

    def collector_directory(self) -> Path | None:
        configured = get_settings().collector.directory
        if configured:
            return Path(configured)
        with connection("etl") as conn:
            row = conn.execute(
                """select params ->> 'import_dir' as dir from meta.load_runs
                    where source_code = %s and params ? 'import_dir' and status in ('success', 'partial')
                    order by id desc limit 1""", (COLLECTOR_SOURCE,)).fetchone()
        return Path(row["dir"]) if row and row["dir"] else None

    def collector_status(self, limit: int = 7) -> dict | None:
        """Последние сборы по журналу сборщика runs.jsonl."""
        directory = self.collector_directory()
        if directory is None:
            return None
        journal = directory / "runs.jsonl"
        runs: list[dict] = []
        if journal.is_file():
            for line in journal.read_text(encoding="utf-8").splitlines():
                try:
                    runs.append(json.loads(line))
                except ValueError:
                    continue
        success = [r for r in runs if r.get("status") in ("success", "partial")]
        last = runs[-1] if runs else None
        now = datetime.now(timezone.utc)
        return {"directory": str(directory), "found": journal.is_file(), "runs": list(reversed(runs[-limit:])),
                "running": collector_running(directory, now),
                "last": last, "last_success_at": success[-1].get("finished_at") if success else None,
                "notice": collector_notice(runs, now)}

    def check_collector(self) -> None:
        """Новые файлы сборщика ставятся в очередь на импорт."""
        if not get_settings().collector.enabled or COLLECTOR_SOURCE not in self.runner.sources:
            return
        directory = self.collector_directory()
        if directory is None:
            return
        if not directory.is_dir():
            log.warning("Папка сборщика вакансий %s не найдена", directory)
            return
        with connection("etl") as conn:
            imported = {r["file_name"] for r in conn.execute(
                """select substr(url, length('collector:') + 1) as file_name from raw.files
                    where source_code = %s and url like 'collector:%%'""", (COLLECTOR_SOURCE,)).fetchall()}
            since = conn.execute(
                """select max(started_at) as t from meta.load_runs
                    where source_code = %s and params ? 'import_dir' and status in ('success', 'partial')""",
                (COLLECTOR_SOURCE,)).fetchone()["t"]
        files = new_collector_files(directory, imported, since)
        if files:
            log.info("В папке сборщика новые файлы (%s)", ", ".join(p.name for p in files[:5]) + (" …" if len(files) > 5 else ""))
            self._run(COLLECTOR_SOURCE, f"(импорт {len(files)} новых файлов сборщика)", {"import_dir": str(directory)})
