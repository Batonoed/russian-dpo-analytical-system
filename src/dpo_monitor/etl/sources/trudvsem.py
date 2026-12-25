"""Вакансии портала «Работа России» (opendata.trudvsem.ru).

Сначала страницы API или файлы сборщика пишутся в сырой gzip JSONL без персональных данных,
затем версии вакансий идут в stg, текущее состояние в core. Скачанные окна времени хранятся в папке pending
до записи в базу, поэтому прерванная загрузка продолжается с недостающих окон. Окно загрузки начинается за 48 ч до метки,
так как портал публикует часть вакансий с опозданием. Полный срез отмечает закрытые вакансии.

Параметры – full (полный срез), date_from и date_to (окно без сдвига метки), import_dir (файлы сборщика),
reclassify (только пересчёт признаков).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dpo_monitor import paths
from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunContext, Source, TransferProgress
from dpo_monitor.etl.territories import TerritoryIndex
from dpo_monitor.etl.vacancy_rules import RULES_VERSION, detect_dpo, detect_training, strip_pii
from dpo_monitor.settings import get_settings

API_URL = "http://opendata.trudvsem.ru/api/v1/vacancies"
# Очистка промежуточного слоя: строк в порции и порций за одну загрузку
PURGE_BATCH = 50_000
PURGE_MAX_BATCHES = 20
PAGE_SIZE = 100
WINDOW_LIMIT = PAGE_SIZE * 100
FULL_START = datetime(2010, 1, 1, tzinfo=timezone.utc)
LATE_ARRIVAL_LOOKBACK = timedelta(hours=48)
FULL_EVERY_DAYS = 30
BATCH = 20_000
WORKERS = 8  # портал отвечает на запрос 2–12 с, но параллельные запросы не замедляет
PROGRESS_EVERY = 60.0  # с, запись хода скачивания в журнал
RETRIES = 8  # портал временами обрывает соединения на минуты, паузы между попытками до 2 мин
STAMP = "%Y%m%dT%H%M%S%f"

STG_COLUMNS = ("vacancy_id", "date_modify", "file_id", "fetched_at", "creation_date", "region_code_raw", "territory_code",
               "job_name", "typical_position", "profession_code", "specialisation", "qualification", "requirements", "duty",
               "education", "experience_years", "salary_min", "salary_max", "employment", "schedule", "work_places",
               "source_type", "employer_inn", "employer_name", "employer_is_ie", "address", "vacancy_url", "requires_dpo",
               "dpo_markers", "requires_training", "training_markers", "run_id")
CORE_COLUMNS = [c for c in STG_COLUMNS if c not in ("file_id", "fetched_at", "region_code_raw", "requirements", "duty", "run_id")]


def fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def window_name(start: datetime, end: datetime, records: int, fetched: datetime) -> str:
    return f"w_{start:{STAMP}}_{end:{STAMP}}_{records}_{fetched:{STAMP}}.jsonl.gz"


def parse_window_name(name: str) -> tuple[datetime, datetime, int, datetime] | None:
    parts = name.removesuffix(".jsonl.gz").split("_")
    if len(parts) != 5 or parts[0] != "w" or not name.endswith(".jsonl.gz"):
        return None
    try:
        start, end, fetched = (datetime.strptime(v, STAMP).replace(tzinfo=timezone.utc) for v in (parts[1], parts[2], parts[4]))
        return start, end, int(parts[3]), fetched
    except ValueError:
        return None


def gaps(start: datetime, end: datetime, covered: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Части окна [start, end], не покрытые скачанными окнами."""
    result, cursor = [], start
    for s, e in sorted(covered):
        if s > cursor:
            result.append((cursor, min(s, end)))
        cursor = max(cursor, e)
        if cursor >= end:
            break
    if cursor < end:
        result.append((cursor, end))
    return [(s, e) for s, e in result if e > s]


def _pages(window: tuple[datetime, datetime, int]) -> int:
    return min(100, -(-window[2] // PAGE_SIZE))


def human_size(size: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024 or unit == "ГБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal(value) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _int(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _address(vacancy: dict) -> str | None:
    """Адрес отличает повторную публикацию от вакансий одного работодателя в разных точках."""
    addresses = (vacancy.get("addresses") or {}).get("address") or []
    if isinstance(addresses, dict):
        addresses = [addresses]
    for item in addresses:
        location = _text((item or {}).get("location"))
        if location:
            return location[:500]
    return None


def to_stg_row(vacancy: dict, territories: TerritoryIndex) -> tuple[dict | None, str | None]:
    """Типизация записи. Возвращает строку или причину отклонения."""
    vacancy_id = _text(vacancy.get("id"))
    if not vacancy_id:
        return None, "нет идентификатора вакансии"
    try:
        date_modify = datetime.strptime(vacancy["date_modify"], "%Y-%m-%dT%H:%M:%S%z")
    except (KeyError, TypeError, ValueError):
        return None, f"{vacancy_id} – некорректное время изменения {vacancy.get('date_modify')!r}"
    try:
        creation = date.fromisoformat(vacancy["creation-date"]) if vacancy.get("creation-date") else None
    except ValueError:
        creation = None
    region_code = _text((vacancy.get("region") or {}).get("region_code"))
    company = vacancy.get("company") or {}
    salary_min, salary_max = _decimal(vacancy.get("salary_min")), _decimal(vacancy.get("salary_max"))
    if salary_min is not None and salary_max is not None and salary_max < salary_min:
        salary_min, salary_max = salary_max, salary_min
    requirement = vacancy.get("requirement") or {}
    markers = detect_dpo(vacancy)
    training = detect_training(vacancy)
    fetched = vacancy.get("_fetched_at")
    return {
        "vacancy_id": vacancy_id,
        "date_modify": date_modify,
        "fetched_at": datetime.fromisoformat(fetched.replace("Z", "+00:00")) if fetched else datetime.now(timezone.utc),
        "creation_date": creation,
        "region_code_raw": region_code,
        "territory_code": territories.resolve_kladr(region_code),
        "job_name": _text(vacancy.get("job-name")),
        "typical_position": _text(vacancy.get("typicalPosition")),
        "profession_code": _text(vacancy.get("code_profession")),
        "specialisation": _text((vacancy.get("category") or {}).get("specialisation")),
        "qualification": _text(vacancy.get("qualification")),
        "requirements": _text(vacancy.get("requirements")),
        "duty": _text(vacancy.get("duty")),
        "education": _text(requirement.get("education")),
        "experience_years": _int(requirement.get("experience")),
        "salary_min": salary_min,
        "salary_max": salary_max,
        "employment": _text(vacancy.get("employment")),
        "schedule": _text(vacancy.get("schedule")),
        "work_places": _int(vacancy.get("work_places")),
        "source_type": _text(vacancy.get("source")),
        "employer_inn": _text(company.get("inn")),
        "employer_name": _text(company.get("name")),
        "employer_is_ie": bool(company.get("is_individual_entrepreneur")),
        "address": _address(vacancy),
        "vacancy_url": _text(vacancy.get("vac_url")),
        "requires_dpo": bool(markers),
        "dpo_markers": markers,
        "requires_training": bool(training),
        "training_markers": training,
    }, None


def collector_files(directory: Path) -> list[Path]:
    """Готовые файлы сборщика. Части незаконченного сбора лежат в pending, сборщик их допишет и удалит сам."""
    return sorted(p for p in directory.rglob("*.jsonl.gz") if "pending" not in p.relative_to(directory).parts and p.is_file())


class TrudvsemSource(Source):
    code = "trudvsem_vacancies"
    name = "Вакансии «Работы России»"
    description = "Вакансии портала с регионом и требованиями."
    notes = ("Вакансии общероссийского портала с регионом, требованиями и датой публикации. Основной источник "
             "спроса на обучение. Первый запуск без метки делает полный срез (несколько часов). Обновляется "
             "ежедневно. Часть вакансий портал выкладывает с опозданием больше 12 часов.")
    access_method = "api"
    data_format = "json"
    update_frequency = "Ежедневно"
    # Расписания нет, пока работает внешний сборщик, его файлы импортируются автоматически
    default_schedule = None
    quality_scope = "vacancies"
    light_marts = False

    def run(self, ctx: RunContext) -> None:
        self._reclassify_if_needed(ctx)
        if ctx.params.get("reclassify") and not ctx.params.get("import_dir") and not ctx.params.get("full") \
                and not ctx.params.get("date_from"):
            return
        if ctx.params.get("import_dir"):
            self._import_dir(ctx, Path(ctx.params["import_dir"]))
            self._purge_superseded(ctx)
            return
        started = datetime.now(timezone.utc)
        watermark = ctx.get_watermark()
        last_full = self._last_full(ctx)
        if ctx.params.get("date_from"):
            start = datetime.fromisoformat(ctx.params["date_from"]).replace(tzinfo=timezone.utc)
            end = datetime.fromisoformat(ctx.params["date_to"]).replace(tzinfo=timezone.utc) if ctx.params.get("date_to") else started
            mode = "window"
        elif ctx.params.get("full") or not watermark or not last_full or started - last_full > timedelta(days=FULL_EVERY_DAYS):
            start, end, mode = FULL_START, started, "full"
        else:
            start, end, mode = datetime.fromisoformat(watermark) - LATE_ARRIVAL_LOOKBACK, started, "incremental"
        ctx.info(f"Режим «{dict(full='полный срез', incremental='изменения', window='выборочное окно')[mode]}», "
                 f"окно {fmt(start)} – {fmt(end)}")

        storage = paths.runtime_root() / "files" / self.code
        storage.mkdir(parents=True, exist_ok=True)
        stats = {"records": 0, "truncated": 0, "windows": 0, "fetched_from": started}
        windows = self._collect(ctx, start, end, storage / "pending", stats)
        ctx.progress.finish()
        ctx.info(f"Получено записей {stats['records']}, окон {stats['windows']}, запросов {ctx.http.requests}, "
                 f"скачано {human_size(ctx.progress.received_bytes)}")
        if stats["truncated"]:
            ctx.warning(f"Окон с превышением лимита API {stats['truncated']}, часть записей не получена")

        # gzip допускает склейку, файл загрузки – окна подряд
        part = storage / f"run{ctx.run_id}_{mode}.jsonl.gz.part"
        with open(part, "wb") as out:
            for window in windows:
                out.write(window.read_bytes())
        if not windows:
            with gzip.GzipFile(part, "wb", mtime=0):
                pass
        path = self._finalize_file(part)
        complete_snapshot = mode == "full" and not stats["truncated"]
        new_watermark = end.isoformat() if mode != "window" else None
        with connection("etl") as conn:
            file_id, _ = self._register_file(conn, ctx, path, url=API_URL, label=f"{mode}:{fmt(start)}..{fmt(end)}")
            # Окна прерванной загрузки скачаны раньше, срез считается с самого раннего из них
            self._process_file(ctx, conn, file_id, path, snapshot_started=stats["fetched_from"] if complete_snapshot else None,
                               watermark=new_watermark, mode=mode)
        for window in windows:
            window.unlink(missing_ok=True)
        self._purge_superseded(ctx)

    def _purge_superseded(self, ctx: RunContext) -> None:
        """Версии вакансий в stg, заменённые более новыми в core, удаляются через storage.stg_superseded_days дней.
        Без этого stg рос на ~60 МБ в день и к декабрю 2026 был втрое больше core. Текущие версии остаются – по ним
        работают проверки качества и пересчёт признаков, исходные файлы остаются в raw для повторного разбора.

        Удаление идёт порциями, каждая в своей транзакции: одно большое удаление писало гигабайты журнала
        транзакций при почти заполненном диске. За загрузку удаляется не больше PURGE_MAX_BATCHES порций,
        накопленное раньше уходит за несколько загрузок. Место освобождённых строк PostgreSQL занимает новыми."""
        days = get_settings().storage.stg_superseded_days
        deleted = 0
        for _ in range(PURGE_MAX_BATCHES):
            ctx.check_cancelled()
            with connection("etl") as conn:
                batch = conn.execute(
                    """delete from stg.trudvsem_vacancies where ctid = any (array(
                           select s.ctid from stg.trudvsem_vacancies s
                             join core.vacancies v on v.vacancy_id = s.vacancy_id and s.date_modify < v.date_modify
                             join raw.files f on f.id = s.file_id and f.fetched_at < now() - make_interval(days => %s)
                            limit %s))""", (days, PURGE_BATCH)).rowcount
            deleted += batch
            if batch < PURGE_BATCH:
                break
        if deleted:
            ctx.info(f"Из промежуточного слоя удалено устаревших версий вакансий {deleted}")

    def _reclassify_if_needed(self, ctx: RunContext) -> None:
        """Пересчёт признаков загруженных вакансий при смене RULES_VERSION или по параметру reclassify."""
        with connection("etl") as conn:
            row = conn.execute("select version from meta.classifier_versions where code = 'vacancy_rules'").fetchone()
            if row and row["version"] == RULES_VERSION and not ctx.params.get("reclassify"):
                return
            ctx.info(f"Пересчёт признаков вакансий по словарю версии {RULES_VERSION}"
                     f"{' (была ' + row['version'] + ')' if row else ''}")
            conn.execute("""create temp table tmp_cls (vacancy_id text, date_modify timestamptz, requires_dpo boolean,
                            dpo_markers text[], requires_training boolean, training_markers text[]) on commit drop""")
            total = 0
            with conn.cursor(name="reclassify_src") as source:
                source.itersize = BATCH
                source.execute("""select vacancy_id, date_modify, job_name, requirements, duty, qualification
                                    from stg.trudvsem_vacancies""")
                while rows := source.fetchmany(BATCH):
                    ctx.check_cancelled()
                    with conn.cursor().copy("copy tmp_cls from stdin") as copy:
                        for r in rows:
                            dpo, training = detect_dpo(r), detect_training(r)
                            copy.write_row((r["vacancy_id"], r["date_modify"], bool(dpo), dpo, bool(training), training))
                    total += len(rows)
                    if total % (BATCH * 25) == 0:
                        ctx.info(f"Пересчитано версий вакансий {total}")
            conn.execute("create index on tmp_cls (vacancy_id, date_modify)")
            changed_stg = conn.execute(
                """update stg.trudvsem_vacancies s
                      set requires_dpo = t.requires_dpo, dpo_markers = t.dpo_markers,
                          requires_training = t.requires_training, training_markers = t.training_markers
                     from tmp_cls t
                    where t.vacancy_id = s.vacancy_id and t.date_modify = s.date_modify
                      and (s.dpo_markers, s.training_markers) is distinct from (t.dpo_markers, t.training_markers)""").rowcount
            changed_core = conn.execute(
                """update core.vacancies v
                      set requires_dpo = s.requires_dpo, dpo_markers = s.dpo_markers,
                          requires_training = s.requires_training, training_markers = s.training_markers
                     from stg.trudvsem_vacancies s
                    where s.vacancy_id = v.vacancy_id and s.date_modify = v.date_modify
                      and (v.dpo_markers, v.training_markers) is distinct from (s.dpo_markers, s.training_markers)""").rowcount
            conn.execute(
                """insert into meta.classifier_versions (code, version, applied_at, records) values ('vacancy_rules', %s, now(), %s)
                   on conflict (code) do update set version = excluded.version, applied_at = excluded.applied_at,
                                                    records = excluded.records""", (RULES_VERSION, total))
        ctx.info(f"Признаки пересчитаны, версий {total}, изменено версий {changed_stg}, вакансий {changed_core}")

    def _last_full(self, ctx: RunContext) -> datetime | None:
        with connection("etl") as conn:
            row = conn.execute(
                """select max(started_at) as t from meta.load_runs
                    where source_code = %s and status in ('success', 'partial') and params ? 'full_snapshot'""",
                (self.code,)).fetchone()
        return row["t"]

    def _collect(self, ctx: RunContext, start: datetime, end: datetime, pending: Path, stats: dict) -> list[Path]:
        """Скачивает окно [start, end] частями не больше WINDOW_LIMIT записей. Возвращает файлы частей по порядку."""
        pending.mkdir(parents=True, exist_ok=True)
        done: list[tuple[datetime, datetime, Path]] = []
        for path in sorted(pending.glob("w_*.jsonl.gz")):
            info = parse_window_name(path.name)
            if info is None or info[0] < start or info[1] > end or any(s < info[1] and info[0] < e for s, e, _ in done):
                path.unlink(missing_ok=True)
                continue
            done.append((info[0], info[1], path))
            stats["records"] += info[2]
            stats["fetched_from"] = min(stats["fetched_from"], info[3])
        if done:
            ctx.info(f"Продолжение прерванной загрузки, уже скачано окон {len(done)}, записей {stats['records']}")

        ctx.http.retries = RETRIES
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            try:
                windows = self._plan(ctx, pool, gaps(start, end, [(s, e) for s, e, _ in done]), stats)
                self._fetch(ctx, pool, windows, pending, stats, done)
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        stats["windows"] = len(done)
        return [path for _, _, path in sorted(done)]

    def _plan(self, ctx: RunContext, pool: ThreadPoolExecutor, spans: list[tuple[datetime, datetime]],
              stats: dict) -> list[tuple[datetime, datetime, int]]:
        """Делит окна пополам, пока в окне больше WINDOW_LIMIT записей. Число записей окон запрашивается параллельно."""
        windows, level = [], spans
        while level:
            totals = list(pool.map(lambda span: self._total(ctx, *span), level))
            following = []
            for (s, e), total in zip(level, totals):
                if total == 0:
                    continue
                if total > WINDOW_LIMIT and e - s > timedelta(seconds=1):
                    middle = s + (e - s) / 2
                    following += [(s, middle), (middle, e)]
                    continue
                if total > WINDOW_LIMIT:
                    stats["truncated"] += 1
                windows.append((s, e, min(total, WINDOW_LIMIT)))
            level = following
        if windows:
            ctx.info(f"К скачиванию окон {len(windows)}, записей {sum(w[2] for w in windows)}, "
                     f"страниц {sum(_pages(w) for w in windows)}")
        return sorted(windows)

    def _fetch(self, ctx: RunContext, pool: ThreadPoolExecutor, windows: list[tuple[datetime, datetime, int]],
               pending: Path, stats: dict, done: list) -> None:
        """Страницы всех окон идут через общую очередь. Окно пишется в pending, когда скачаны все его страницы."""
        def fetch(window: tuple[datetime, datetime, int], page: int) -> list:
            response = ctx.http.get(API_URL, params={"limit": PAGE_SIZE, "offset": page,
                                                     "modifiedFrom": fmt(window[0]), "modifiedTo": fmt(window[1])})
            return ((response.json().get("results") or {}).get("vacancies")) or []

        remaining = {i: _pages(w) for i, w in enumerate(windows)}
        pages_total = sum(remaining.values())
        tasks = iter([(i, page) for i, n in remaining.items() for page in range(n)])
        buffers: dict[int, dict[int, list]] = {i: {} for i in remaining}
        running: dict = {}
        pages_done, page_records, bytes_before, logged_at = 0, 0, ctx.progress.received_bytes, time.monotonic()
        resumed = stats["records"]

        def submit() -> None:
            task = next(tasks, None)
            if task is not None:
                running[pool.submit(fetch, windows[task[0]], task[1])] = task

        for _ in range(WORKERS * 2):
            submit()
        while running:
            # Ожидание с таймаутом, чтобы скорость обновлялась и пока ответы задерживаются
            finished, _ = wait(running, timeout=TransferProgress.SAVE_EVERY, return_when=FIRST_COMPLETED)
            ctx.progress.save()
            for future in finished:
                i, page = running.pop(future)
                buffers[i][page] = future.result()
                remaining[i] -= 1
                pages_done += 1
                page_records += len(buffers[i][page])
                if remaining[i] == 0:
                    done.append(self._save_window(pending, windows[i], buffers.pop(i), stats))
                submit()
            if pages_done:  # полный объём оценивается по средней скачанной странице
                per_page = (ctx.progress.received_bytes - bytes_before) / pages_done
                ctx.progress.estimate_total(int(ctx.progress.received_bytes + per_page * (pages_total - pages_done)))
            if time.monotonic() - logged_at >= PROGRESS_EVERY:
                logged_at = time.monotonic()
                speed = ctx.progress.current_speed()
                ctx.info(f"Скачано страниц {pages_done} из {pages_total}, записей {resumed + page_records}, "
                         f"{human_size(ctx.progress.received_bytes)}" + (f", {human_size(speed)}/с" if speed else ""))

    @staticmethod
    def _save_window(pending: Path, window: tuple[datetime, datetime, int], pages: dict[int, list],
                     stats: dict) -> tuple[datetime, datetime, Path]:
        fetched = datetime.now(timezone.utc)
        records = [strip_pii(item.get("vacancy", item)) for page in sorted(pages) for item in pages[page]]
        path = pending / window_name(window[0], window[1], len(records), fetched)
        part = path.with_name(path.name + ".part")
        with gzip.GzipFile(part, "wb", mtime=0) as raw:
            for vacancy in records:
                vacancy["_fetched_at"] = fmt(fetched)
                raw.write((json.dumps(vacancy, ensure_ascii=False) + "\n").encode("utf-8"))
        os.replace(part, path)
        stats["records"] += len(records)
        return window[0], window[1], path

    def _total(self, ctx: RunContext, start: datetime, end: datetime) -> int:
        response = ctx.http.get(API_URL, params={"limit": 1, "offset": 0, "modifiedFrom": fmt(start), "modifiedTo": fmt(end)})
        payload = response.json()
        if str(payload.get("status")) == "404":
            return 0
        return int((payload.get("meta") or {}).get("total") or 0)

    def _import_dir(self, ctx: RunContext, directory: Path) -> None:
        if not directory.is_dir():
            raise RuntimeError(f"Каталог {directory} не найден")
        files = collector_files(directory)
        ctx.info(f"Импорт файлов сборщика из {directory}, найдено {len(files)}")
        storage = paths.runtime_root() / "files" / self.code
        storage.mkdir(parents=True, exist_ok=True)
        # Файл отмечается импортированным только вместе с записью, поэтому импортированные пропускаются по имени,
        # не перечитывая их
        with connection("etl") as conn:
            imported = {r["url"] for r in conn.execute(
                "select url from raw.files where source_code = %s and url like 'collector:%%'", (self.code,))}
        found = len(files)
        files = [f for f in files if f"collector:{f.name}" not in imported]
        ctx.info(f"Новых файлов {len(files)}, импортировано раньше {found - len(files)}")
        if files:
            ctx.progress.begin_files(sum(f.stat().st_size for f in files))
        for source_file in files:
            ctx.check_cancelled()
            full = source_file.name.endswith("_full.jsonl.gz")
            part = storage / f"import_{source_file.name}.part"
            records = 0
            first_fetched = None  # части полного среза качаются несколько дней, срез считается с самой ранней
            read = 0
            ctx.progress.started()
            try:
                with gzip.open(source_file, "rt", encoding="utf-8") as src, gzip.GzipFile(part, "wb", mtime=0) as dst:
                    packed = src.buffer.fileobj  # позиция в сжатом файле – прочитанный объём
                    for line in src:
                        if not line.strip():
                            continue
                        vacancy = strip_pii(json.loads(line))
                        fetched = vacancy.get("_fetched_at")
                        if fetched and (first_fetched is None or fetched < first_fetched):
                            first_fetched = fetched
                        dst.write((json.dumps(vacancy, ensure_ascii=False) + "\n").encode("utf-8"))
                        records += 1
                        if records % 2000 == 0:
                            ctx.progress.local(packed.tell() - read)
                            read = packed.tell()
                ctx.progress.local(source_file.stat().st_size - read)
            finally:
                ctx.progress.finished()
            path = self._finalize_file(part)
            # Файл отмечается импортированным в транзакции записи, после сбоя записи он импортируется заново
            with connection("etl") as conn:
                file_id, is_new = self._register_file(conn, ctx, path, url=f"collector:{source_file.name}",
                                                      label=source_file.name)
                if not is_new:
                    ctx.info(f"{source_file.name} – уже импортирован, пропуск")
                    continue
                ctx.info(f"{source_file.name} – записей {records}{' (полный срез)' if full else ''}")
                snapshot = datetime.fromisoformat(first_fetched.replace("Z", "+00:00")) if full and first_fetched else None
                self._process_file(ctx, conn, file_id, path, snapshot_started=snapshot, watermark=None, mode="import")

    @staticmethod
    def _finalize_file(part: Path) -> Path:
        digest = hashlib.sha256(part.read_bytes()).hexdigest()
        final = part.with_name(f"{digest[:16]}.jsonl.gz")
        if final.exists():
            part.unlink()
        else:
            os.replace(part, final)
        return final

    def _register_file(self, conn, ctx: RunContext, path: Path, url: str, label: str) -> tuple[int, bool]:
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        row = conn.execute("select id from raw.files where source_code = %s and sha256 = %s", (self.code, sha)).fetchone()
        if row:
            return row["id"], False
        file_id = conn.execute(
            """insert into raw.files (source_code, run_id, url, file_name, period_label, sha256, size_bytes, storage_path)
               values (%s, %s, %s, %s, %s, %s, %s, %s) returning id""",
            (self.code, ctx.run_id, url, path.name, label, sha, len(data), str(path.relative_to(paths.runtime_root()))),
        ).fetchone()["id"]
        return file_id, True

    def _process_file(self, ctx: RunContext, conn, file_id: int, path: Path, snapshot_started: datetime | None,
                      watermark: str | None, mode: str) -> None:
        """Запись файла в stg и core в транзакции conn."""
        territories = TerritoryIndex(conn)
        conn.execute(f"create temp table tmp_vac (like stg.trudvsem_vacancies including defaults) on commit drop")
        batch, rejected, unknown_regions, max_modify = [], 0, set(), None
        with gzip.open(path, "rt", encoding="utf-8") as source:
            for line in source:
                if not line.strip():
                    continue
                ctx.stats.received += 1
                row, problem = to_stg_row(json.loads(line), territories)
                if problem:
                    rejected += 1
                    if rejected <= 20:
                        ctx.warning(f"Запись отклонена – {problem}")
                    continue
                if row["territory_code"] is None:
                    unknown_regions.add(row["region_code_raw"])
                max_modify = max(max_modify, row["date_modify"]) if max_modify else row["date_modify"]
                batch.append(row)
                if len(batch) >= BATCH:
                    ctx.check_cancelled()
                    self._write_batch(ctx, conn, file_id, batch)
                    batch = []
        if batch:
            self._write_batch(ctx, conn, file_id, batch)
        ctx.stats.rejected += rejected
        if unknown_regions:
            ctx.warning(f"Коды регионов не найдены в справочнике территорий ({sorted(str(c) for c in unknown_regions)[:20]})")

        closed = 0
        if snapshot_started is not None:
            closed = conn.execute(
                """update core.vacancies set closed_at = %s
                    where closed_at is null and last_seen_at < %s and first_seen_at < %s""",
                (snapshot_started, snapshot_started, snapshot_started)).rowcount
            conn.execute("update meta.load_runs set params = params || '{\"full_snapshot\": true}' where id = %s", (ctx.run_id,))
            ctx.info(f"Полный срез отметил закрытых вакансий {closed}")
        if watermark:
            ctx.set_watermark(conn, watermark)
        elif mode == "import" and max_modify:
            current = ctx.get_watermark()
            if current is None or max_modify > datetime.fromisoformat(current):
                ctx.set_watermark(conn, max_modify.isoformat())
        ctx.checkpoint(conn)

    def _write_batch(self, ctx: RunContext, conn, file_id: int, batch: list[dict]) -> None:
        conn.execute("truncate tmp_vac")
        with conn.cursor().copy(f"copy tmp_vac ({', '.join(STG_COLUMNS)}) from stdin") as copy:
            for row in batch:
                copy.write_row(tuple(file_id if c == "file_id" else ctx.run_id if c == "run_id" else row[c] for c in STG_COLUMNS))
        conn.execute(f"""insert into stg.trudvsem_vacancies ({', '.join(STG_COLUMNS)})
                         select {', '.join(STG_COLUMNS)} from tmp_vac on conflict (vacancy_id, date_modify) do nothing""")
        cols = ", ".join(CORE_COLUMNS)
        # Атрибуты заменяет только более новая версия, файлы могут идти не по порядку
        updates = ", ".join(
            f"{c} = case when excluded.date_modify > core.vacancies.date_modify then excluded.{c} else core.vacancies.{c} end"
            for c in CORE_COLUMNS if c != "vacancy_id")
        changed = conn.execute(
            """select count(*) as n from (select vacancy_id, max(date_modify) as dm from tmp_vac group by vacancy_id) l
                 join core.vacancies v using (vacancy_id) where l.dm > v.date_modify""").fetchone()["n"]
        counts = conn.execute(
            f"""with latest as (
                    select distinct on (vacancy_id) * from tmp_vac order by vacancy_id, date_modify desc, fetched_at desc),
                seen as (
                    select vacancy_id, min(fetched_at) as first_seen, max(fetched_at) as last_seen from tmp_vac group by vacancy_id),
                up as (
                    insert into core.vacancies ({cols}, first_seen_at, last_seen_at, first_run_id, last_run_id)
                    select {', '.join('l.' + c for c in CORE_COLUMNS)}, s.first_seen, s.last_seen, %(run)s, %(run)s
                      from latest l join seen s using (vacancy_id)
                    on conflict (vacancy_id) do update
                       set {updates},
                           first_seen_at = least(core.vacancies.first_seen_at, excluded.first_seen_at),
                           last_seen_at = greatest(core.vacancies.last_seen_at, excluded.last_seen_at),
                           closed_at = case when excluded.last_seen_at > coalesce(core.vacancies.closed_at, '-infinity')
                                            then null else core.vacancies.closed_at end,
                           last_run_id = excluded.last_run_id
                     where excluded.date_modify > core.vacancies.date_modify
                        or excluded.last_seen_at > core.vacancies.last_seen_at
                    returning (xmax = 0) as inserted)
                select count(*) filter (where inserted) as inserted from up""",
            {"run": ctx.run_id},
        ).fetchone()
        ctx.stats.inserted += counts["inserted"]
        ctx.stats.updated += changed
        ctx.stats.unchanged += len(batch) - counts["inserted"] - changed
