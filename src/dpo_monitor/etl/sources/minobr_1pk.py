"""Своды формы № 1-ПК Минобрнауки России.

Архив года обрабатывается, если его контрольная сумма новая. Значения – upsert по году, территории,
разделу, строке и графе. Изменение структуры бланка создаёт новую версию. Для версии хранится разметка
ячеек (поле ввода или «Х» по большинству книг) и соответствие ячеек справочнику показателей.

Параметры – years, force (повторно обработать архив), reparse (разобрать сохранённые архивы без сайта),
cells_only (только разметка ячеек и справочник показателей), upload и file_name (свод, загруженный инженером
из файла, когда сайт не отдаёт данные).

Своды с 2018 года – архивы книг по РФ, округам и субъектам (zip, за 2018 год rar). Своды 2014–2017 годов
опубликованы одной книгой по РФ (xlsx, за 2015 год xls). Архив rar распаковывается встроенной в Windows
утилитой tar.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from collections import Counter
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urljoin

from dpo_monitor import paths
from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunContext, RunParamsError, Source
from dpo_monitor.etl.control_ratios import sync_rules
from dpo_monitor.etl.form1pk import Workbook, parse_workbook, section_sort_key
from dpo_monitor.etl.http import SourceUnavailable, not_a_file, problem_kind
from dpo_monitor.etl.pk_catalog import catalog_outdated, needs_rebuild, reset_catalog, sync_catalog
from dpo_monitor.etl.territories import TerritoryIndex

PAGE_URL = "https://minobrnauki.gov.ru/action/stat/added/"
FORM_CODE = "1-PK"
MIN_YEAR = 2014
FILE_TYPES = (".zip", ".rar", ".xlsx", ".xls")
PARAMS = {"years", "force", "reparse", "cells_only", "upload", "file_name"}
UPLOAD_DIR = "upload"  # files/minobr_1pk/upload – своды, загруженные вручную
LINK_RE = re.compile(r'href="([^"]+\.(?:zip|rar|xlsx?|7z))"[^>]*>([^<]*)', re.IGNORECASE)


def discover_archives(html: str) -> dict[int, str]:
    """Год → ссылка на архив."""
    found: dict[int, str] = {}
    for href, text in LINK_RE.findall(html):
        match = re.search(r"(20\d{2})\s*год", text) or re.search(r"(20\d{2})(?!.*20\d{2})", unquote(href))
        if match:
            found.setdefault(int(match.group(1)), urljoin(PAGE_URL, href))
    return found


def workbook_files(file_name: str, content: bytes) -> list[tuple[str, bytes]]:
    """Книги Excel из скачанного файла. Имена с путём внутри архива, разделитель «/»."""
    suffix = Path(file_name).suffix.lower()
    if suffix in (".xlsx", ".xls"):
        return [(file_name, content)]
    if suffix == ".rar":
        return _rar_books(content)
    archive = zipfile.ZipFile(BytesIO(content))
    return [(_zip_name(info), archive.read(info)) for info in archive.infolist()
            if _zip_name(info).lower().endswith((".xlsx", ".xls"))]


def _rar_books(content: bytes) -> list[tuple[str, bytes]]:
    # Встроенный в Windows tar (libarchive) читает rar. Tar из других пакетов в PATH, например из Git, rar не умеет
    system_tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
    tar = str(system_tar) if system_tar.exists() else shutil.which("tar")
    if tar is None:
        raise RunParamsError("Для распаковки архива rar нужна утилита tar (в Windows 10 и 11 она встроенная)")
    with tempfile.TemporaryDirectory(prefix="dpo_rar_") as tmp:
        archive = Path(tmp) / "svod.rar"
        archive.write_bytes(content)
        out = Path(tmp) / "books"
        out.mkdir()
        result = subprocess.run([tar, "-xf", str(archive), "-C", str(out)], capture_output=True, timeout=600)
        if result.returncode != 0:
            raise RuntimeError(f"Архив rar не распакован, {result.stderr.decode(errors='replace')[:300]}")
        return sorted((p.relative_to(out).as_posix(), p.read_bytes()) for p in out.rglob("*")
                      if p.is_file() and p.suffix.lower() in (".xlsx", ".xls"))


def _zip_name(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp866")
    except UnicodeError:
        return info.filename


def upload_path(relative: str) -> Path:
    """Файл свода, загруженный вручную. Допускаются только файлы из папки загрузок."""
    root = (paths.runtime_root() / "files" / Minobr1PkSource.code / UPLOAD_DIR).resolve()
    path = (root / Path(relative).name).resolve()
    if path.parent != root:
        raise RunParamsError("Недопустимый путь к файлу свода")
    return path


def expected_types(year: int) -> tuple[str, ...]:
    """В каком виде Минобрнауки публикует свод за год."""
    if year >= 2019:
        return (".zip",)
    if year == 2018:
        return (".rar",)
    return (".xlsx", ".xls")


def form_years(row: dict) -> str:
    """Годы действия версии бланка. Ими версия называется в журнале и на экранах, внутренний номер человеку ничего не говорит."""
    first, last = row["valid_from_year"], row["valid_to_year"]
    return f"{first} г." if first == last else f"{first}–{last} гг."


def version_years(conn, version_id: int) -> str:
    return form_years(conn.execute("select valid_from_year, valid_to_year from core.form_versions where id = %s", (version_id,)).fetchone())


def check_year(year: int, workbooks: dict) -> None:
    """Год в заголовках книг свода совпадает с годом загрузки. Книги без года в заголовке не мешают."""
    years = Counter(wb.year for wb in workbooks.values() if getattr(wb, "year", None))
    if not years:
        return
    found, _ = years.most_common(1)[0]
    if found != year:
        raise RunParamsError(f"Файл содержит свод за {found} год, а загружается свод за {year} год. "
                             f"Выберите файл свода за {year} год")


class Minobr1PkSource(Source):
    code = "minobr_1pk"
    name = "Своды формы № 1-ПК Минобрнауки России"
    description = "Годовые своды по ДПО: обучение, персонал, финансы."
    notes = ("Годовые своды по РФ, федеральным округам и субъектам. Обучение по программам ДПО, персонал, "
             "финансы. Сторона предложения в показателе обеспеченности обучением. Публикуется раз в год, "
             "весной за прошлый год, проверяется раз в месяц.")
    access_method = "file_archive"
    data_format = "xlsx"
    update_frequency = "Ежегодно, весной"
    default_schedule = "0 6 1 * *"
    quality_scope = "pk"
    light_marts = False

    def validate_params(self, params: dict) -> None:
        unknown = sorted(set(params) - PARAMS)
        if unknown:
            raise RunParamsError(f"Неизвестный параметр «{unknown[0]}». Допустимы years, force, reparse, cells_only")
        if "upload" in params:
            years = params.get("years")
            if not (isinstance(years, list) and len(years) == 1):
                raise RunParamsError("Свод из файла загружается за один год, параметр years – список из одного года")
            if not isinstance(params["upload"], str) or not upload_path(params["upload"]).is_file():
                raise RunParamsError("Загруженный файл свода не найден, загрузите его заново")
        for flag in ("force", "reparse", "cells_only"):
            if flag in params and not isinstance(params[flag], bool):
                raise RunParamsError(f"Параметр {flag} принимает значение true или false")
        if "years" in params:
            years = params["years"]
            if not isinstance(years, list) or not years or not all(isinstance(y, int) and not isinstance(y, bool) for y in years):
                raise RunParamsError("Параметр years – непустой список годов, например [2024, 2025]")
            last = date.today().year
            early = [y for y in years if y < MIN_YEAR]
            if early:
                raise RunParamsError(f"Свод за {early[0]} год загрузить нельзя. Минобрнауки публикует своды "
                                     f"с {MIN_YEAR} года")
            future = [y for y in years if y > last]
            if future:
                raise RunParamsError(f"Свод за {future[0]} год ещё не опубликован. Свод за год выходит весной следующего года")

    def run(self, ctx: RunContext) -> None:
        self.validate_params(ctx.params)
        # Разметка ячеек и справочник по сохранённым архивам не зависят от сети
        if self._backfill_cells(ctx):
            ctx.derived_changed = True
        if ctx.params.get("cells_only"):
            return
        if ctx.params.get("reparse"):
            self._reparse(ctx)
            return
        if ctx.params.get("upload"):
            self._load_upload(ctx)
            return
        page = ctx.http.get(PAGE_URL)
        archives = discover_archives(page.text)
        if not archives:
            raise RuntimeError("На странице Минобрнауки не найдено ни одной ссылки на своды 1-ПК")
        ctx.info(f"Найдены своды за годы {', '.join(map(str, sorted(archives)))}")

        years = sorted(ctx.params.get("years") or [max(archives)])
        missing = [y for y in years if y not in archives]
        if missing:
            published = sorted(y for y in archives if y >= MIN_YEAR)
            what = f"за {missing[0]} год" if len(missing) == 1 else f"за {', '.join(map(str, missing))} годы"
            available = (f"Доступны для загрузки своды за {published[0]}–{published[-1]} годы" if published
                         else "Подходящих для загрузки сводов на сайте нет")
            raise RunParamsError(f"Свода {what} на сайте Минобрнауки нет. {available}")
        self._announce_size(ctx, [archives[y] for y in years])
        # От новых к старым, чтобы бланк каждого года сопоставлялся с ближайшим более новым
        for year in sorted(years, reverse=True):
            self._load_year(ctx, year, archives[year], force=bool(ctx.params.get("force")))

    @staticmethod
    def _announce_size(ctx: RunContext, urls: list[str]) -> None:
        """Полный объём загрузки до скачивания – по размерам файлов из HEAD-запросов. Если сайт размер не отдал,
        объём складывается по мере скачивания."""
        sizes = []
        for url in urls:
            try:
                size = ctx.http.request("HEAD", url).headers.get("Content-Length", "")
            except Exception:  # noqa: BLE001 – размер нужен только для журнала загрузок
                return
            if not size.isdigit():
                return
            sizes.append(int(size))
        ctx.progress.begin_files(sum(sizes))

    def _load_year(self, ctx: RunContext, year: int, url: str, force: bool) -> None:
        file_name = unquote(url.rsplit("/", 1)[-1])
        if not file_name.lower().endswith(FILE_TYPES):
            raise RunParamsError(f"{year} – формат файла «{file_name}» не поддерживается, ожидается zip, rar, xlsx или xls")

        started = time.monotonic()
        response = ctx.http.get(url, expect_size=True)
        problem = not_a_file(response, file_name)
        if problem:
            kind = problem_kind(response)
            # Год неудачной загрузки нужен окну «Скачать вручную», у плановой загрузки он в параметрах не указан
            try:
                with connection("etl") as conn:
                    conn.execute("update meta.load_runs set params = params || jsonb_build_object('failed_year', %s) "
                                 "where id = %s", (year, ctx.run_id))
            except Exception:  # noqa: BLE001 – год нужен только окну «Скачать вручную», сбой загрузки важнее
                pass
            if kind == "blocked":
                raise SourceUnavailable(f"{year} – сайт Минобрнауки вместо файла «{file_name}» вернул страницу "
                                        f"ограничения доступа ({problem})", kind=kind)
            # Страница не сохраняется в файлы источника, по ней ошибка разбора архива была бы непонятной
            raise SourceUnavailable(f"{year} – {problem}. Возможно, на сайте Минобрнауки идут технические работы "
                                    f"или файл перенесён. Повторите загрузку позже", kind=kind)
        content = response.content
        ctx.info(f"{year} – скачан {file_name}, {len(content) / 1_048_576:.1f} МБ за {time.monotonic() - started:.1f} с")
        self._process_archive(ctx, year, url, file_name, content, force)

    def _load_upload(self, ctx: RunContext) -> None:
        """Свод, который инженер скачал сам и загрузил кнопкой «Скачать вручную». Дальше тот же путь, что
        у скачанного архива – сырой слой с контрольной суммой, разбор, проверки качества, витрины."""
        year = ctx.params["years"][0]
        path = upload_path(ctx.params["upload"])
        file_name = ctx.params.get("file_name") or path.name
        content = path.read_bytes()
        ctx.progress.begin_files(len(content))
        ctx.progress.local(len(content))
        ctx.info(f"{year} – свод из файла «{file_name}», загружен вручную, {len(content) / 1_048_576:.1f} МБ")
        self._process_archive(ctx, year, f"upload:{file_name}", file_name, content,
                              force=bool(ctx.params.get("force")), expected_year=year)
        path.unlink(missing_ok=True)

    def _reparse(self, ctx: RunContext) -> None:
        """Повторный разбор сохранённых архивов без обращения к сайту."""
        with connection("etl") as conn:
            stored = conn.execute(
                """select distinct on (s.year) s.year, f.url, f.file_name, f.storage_path
                     from core.form_submissions s join raw.files f on f.id = s.file_id
                    order by s.year, f.fetched_at desc""").fetchall()
        years = {int(y) for y in ctx.params.get("years") or []}
        for row in stored:
            if years and row["year"] not in years:
                continue
            path = paths.runtime_root() / row["storage_path"]
            if not path.exists():
                ctx.warning(f"{row['year']} – сохранённый архив {path.name} не найден, год пропущен")
                continue
            self._process_archive(ctx, row["year"], row["url"], row["file_name"], path.read_bytes(), force=True)

    def _process_archive(self, ctx: RunContext, year: int, url: str, file_name: str, content: bytes, force: bool,
                         expected_year: int | None = None) -> None:
        sha = hashlib.sha256(content).hexdigest()
        ctx.info(f"{year} – архив {file_name}, {len(content) / 1_048_576:.1f} МБ, SHA-256 {sha[:12]}…")

        with connection("etl") as conn:
            existing = conn.execute("select id from raw.files where source_code = %s and sha256 = %s",
                                    (self.code, sha)).fetchone()
            already_loaded = existing and conn.execute(
                "select 1 from core.form_submissions where file_id = %s limit 1", (existing["id"],)).fetchone()
        if already_loaded and not force:
            ctx.info(f"{year} – архив не изменился с прошлой загрузки, пропуск")
            return

        storage = paths.runtime_root() / "files" / self.code
        storage.mkdir(parents=True, exist_ok=True)
        stored = storage / f"{year}_{sha[:16]}{Path(file_name).suffix.lower() or '.zip'}"
        if not stored.exists():
            stored.write_bytes(content)

        started = time.monotonic()
        workbooks = self._parse_archive(ctx, year, content, file_name)
        if not workbooks:
            raise RuntimeError(f"{year} – в архиве не удалось разобрать ни одной книги")
        if expected_year is not None:
            check_year(expected_year, workbooks)
        ctx.info(f"{year} – разбор книг занял {time.monotonic() - started:.1f} с")

        started = time.monotonic()
        with connection("etl") as conn:
            if existing:
                file_id = existing["id"]
            else:
                file_id = conn.execute(
                    """insert into raw.files (source_code, run_id, url, file_name, period_label, sha256, size_bytes, storage_path)
                       values (%s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                    (self.code, ctx.run_id, url, file_name, str(year), sha, len(content),
                     str(stored.relative_to(paths.runtime_root()))),
                ).fetchone()["id"]
            version_id, signature = self._ensure_version(ctx, conn, year, workbooks)
            if needs_rebuild(conn, version_id) or catalog_outdated(conn):
                reset_catalog(conn)
                ctx.info(f"{year} – соответствие старых версий бланка пересобирается (бланк встаёт между сопоставленными "
                         f"версиями или обновлены правила сопоставления)")
            total_rules, added_rules = sync_rules(conn, version_id)
            ctx.info(f"{year} – контрольных соотношений в подписях бланка {total_rules}, новых правил качества {added_rules}")
            self._sync_catalog(ctx, conn)
            self._write_values(ctx, conn, year, file_id, version_id, signature, workbooks)
            current = ctx.get_watermark()
            if current is None or year > int(current):
                ctx.set_watermark(conn, str(year))
        ctx.info(f"{year} – запись в хранилище заняла {time.monotonic() - started:.1f} с")

    def _parse_archive(self, ctx: RunContext, year: int, content: bytes, file_name: str) -> dict[str, Workbook]:
        members = workbook_files(file_name, content)
        ctx.info(f"{year} – книг в файле {len(members)}, разбор…")
        result: dict[str, Workbook] = {}
        for index, (name, data) in enumerate(members, 1):
            ctx.check_cancelled()
            try:
                workbook = parse_workbook(data, name)
            except Exception as exc:  # noqa: BLE001 – повреждённая книга не останавливает остальные
                ctx.warning(f"{name} – книга не разобрана ({type(exc).__name__}, {exc})")
                ctx.stats.rejected += 1
                continue
            for warning in workbook.warnings:
                ctx.warning(f"{name} – {warning}")
            result[name] = workbook
            if index % 20 == 0:
                ctx.info(f"{year} – разобрано книг {index} из {len(members)}")
        return result

    def _ensure_version(self, ctx: RunContext, conn, year: int, workbooks: dict[str, Workbook]) -> tuple[int, str]:
        signatures = Counter(wb.structure_signature() for wb in workbooks.values())
        signature, count = signatures.most_common(1)[0]
        if len(signatures) > 1:
            ctx.warning(f"{year} – структура бланка различается между книгами ({len(signatures)} варианта), "
                        f"основной вариант встречается в {count} книгах из {len(workbooks)}")
        same = [wb for wb in workbooks.values() if wb.structure_signature() == signature]
        reference = same[0]

        row = conn.execute("select id, valid_from_year, valid_to_year from core.form_versions where form_code = %s and signature = %s",
                           (FORM_CODE, signature)).fetchone()
        if row:
            conn.execute("update core.form_versions set valid_from_year = least(valid_from_year, %s), "
                         "valid_to_year = greatest(valid_to_year, %s) where id = %s", (year, year, row["id"]))
            ctx.info(f"{year} – бланк совпадает с версией {form_years(row)}")
            if not conn.execute("select 1 from core.form_cells where version_id = %s limit 1", (row["id"],)).fetchone():
                self._write_cells(ctx, conn, row["id"], reference, same)
            return row["id"], signature

        version_id = conn.execute(
            """insert into core.form_versions (form_code, signature, valid_from_year, valid_to_year, approved_by, created_run_id)
               values (%s, %s, %s, %s, %s, %s) returning id""",
            (FORM_CODE, signature, year, year, reference.approved_by, ctx.run_id),
        ).fetchone()["id"]
        with conn.cursor() as cur:
            for order, code in enumerate(sorted(reference.sections, key=section_sort_key), 1):
                s = reference.sections[code]
                cur.execute("insert into core.form_sections (version_id, section_code, title, units, sort_order) values (%s, %s, %s, %s, %s)",
                            (version_id, code, s.title, s.units, order))
                cur.executemany("insert into core.form_rows (version_id, section_code, row_no, name, indent) values (%s, %s, %s, %s, %s)",
                                [(version_id, code, r.no, r.name, r.indent) for r in s.rows.values()])
                cur.executemany("insert into core.form_columns (version_id, section_code, col_no, caption) values (%s, %s, %s, %s)",
                                [(version_id, code, no, caption) for no, caption in s.columns.items()])
        ctx.info(f"{year} – создана новая версия бланка, разделов {len(reference.sections)}")
        self._write_cells(ctx, conn, version_id, reference, same)
        return version_id, signature

    @staticmethod
    def _write_cells(ctx: RunContext, conn, version_id: int, reference: Workbook, workbooks: list[Workbook]) -> None:
        """Разметка ячеек версии. «Х» – ячейка, защищённая в большинстве книг."""
        votes: Counter = Counter()
        for wb in workbooks:
            for code, section in wb.sections.items():
                votes.update((code, row_no, col_no) for row_no, col_no in section.locked)
        rows = []
        for code, section in reference.sections.items():
            for row_no in section.rows:
                for col_no in section.columns:
                    rows.append((version_id, code, row_no, col_no, votes[(code, row_no, col_no)] * 2 < len(workbooks)))
        with conn.cursor() as cur:
            cur.executemany("""insert into core.form_cells (version_id, section_code, row_no, col_no, is_input)
                               values (%s, %s, %s, %s, %s) on conflict do nothing""", rows)
        x_cells = sum(1 for r in rows if not r[4])
        ctx.info(f"Реестр ячеек бланка {version_years(conn, version_id)} – полей ввода {len(rows) - x_cells}, ячеек «Х» {x_cells} "
                 f"(по разметке {len(workbooks)} книг)")

    @staticmethod
    def _sync_catalog(ctx: RunContext, conn) -> bool:
        stats = sync_catalog(conn)
        for version_id, counts in stats.items():
            titles = {"defined": "определено показателей", "same": "совпало", "label": "перенумеровано", "leaf": "по нижнему уровню шапки",
                      "expert": "задано экспертом", "new": "без пары в текущем бланке"}
            ctx.info(f"Справочник показателей, бланк {version_years(conn, version_id)} – " +
                     ", ".join(f"{titles[k]} {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])))
        return bool(stats)

    def _backfill_cells(self, ctx: RunContext) -> bool:
        """Дополняет разметку ячеек и справочник показателей по своду РФ из сохранённого архива.
        Возвращает True, если что-то добавлено.
        """
        with connection("etl") as conn:
            if catalog_outdated(conn):
                reset_catalog(conn)
                ctx.info("Правила сопоставления бланков обновлены, соответствие прежних версий пересобирается")
            incomplete = conn.execute(
                """select count(*) as n from core.form_versions v
                    where not exists (select 1 from core.form_cells c where c.version_id = v.id)
                       or not exists (select 1 from core.pk_indicator_cells m where m.version_id = v.id)""").fetchone()["n"]
        if not incomplete:
            return False
        with connection("etl") as conn:
            pending = conn.execute(
                """select v.id, s.year, s.workbook_name, f.storage_path
                     from core.form_versions v
                     join lateral (select * from core.form_submissions s where s.version_id = v.id
                                    order by (s.territory_code = 'RU') desc, s.year desc limit 1) s on true
                     join raw.files f on f.id = s.file_id
                    where not exists (select 1 from core.form_cells c where c.version_id = v.id)""").fetchall()
        for row in pending:
            ctx.check_cancelled()
            path = paths.runtime_root() / row["storage_path"]
            if not path.exists():
                ctx.warning(f"Бланк {row['year']} г. – архив {path.name} не найден, реестр ячеек не заполнен")
                continue
            member = next(((name, data) for name, data in workbook_files(path.name, path.read_bytes())
                           if name.rsplit("/", 1)[-1] == row["workbook_name"]), None)
            if member is None:
                ctx.warning(f"Бланк {row['year']} г. – в архиве нет книги {row['workbook_name']}")
                continue
            workbook = parse_workbook(member[1], member[0])
            with connection("etl") as conn:
                signature = conn.execute("select signature from core.form_versions where id = %s", (row["id"],)).fetchone()["signature"]
                if workbook.structure_signature() != signature:
                    ctx.warning(f"Бланк {row['year']} г. – структура книги {row['workbook_name']} не совпадает с версией")
                    continue
                self._write_cells(ctx, conn, row["id"], workbook, [workbook])
        with connection("etl") as conn:
            changed = self._sync_catalog(ctx, conn)
            total = conn.execute("select count(*) as n from core.pk_indicators").fetchone()["n"]
        ctx.info(f"Справочник показателей 1-ПК – показателей {total}")
        return bool(pending) or changed

    def _write_values(self, ctx: RunContext, conn, year: int, file_id: int, version_id: int, signature: str,
                      workbooks: dict[str, Workbook]) -> None:
        territories = TerritoryIndex(conn)
        conn.execute("""create temp table tmp_1pk (year int, territory_code text, section_code text, row_no int,
                        col_no int, value numeric) on commit drop""")
        seen: dict[str, str] = {}
        loaded = 0
        for name, wb in sorted(workbooks.items()):
            ctx.check_cancelled()
            short = name.rsplit("/", 1)[-1]
            cells = sum(len(s.cells) for s in wb.sections.values())
            code = territories.resolve_name(wb.territory_name) or territories.resolve_name(Path(short).stem)
            if code is None and len(workbooks) == 1:
                code = "RU"  # своды 2014–2017 годов опубликованы одной книгой по РФ
            problem = None
            if code is None:
                problem = f"территория «{wb.territory_name}» не найдена в справочнике"
            elif wb.year is not None and wb.year != year:
                problem = f"в титульном листе указан {wb.year} год вместо {year}"
            elif wb.structure_signature() != signature:
                problem = "структура бланка отличается от основной"
            elif code in seen:
                problem = f"территория {territories.names[code]} уже загружена из «{seen[code]}»"
            if problem:
                ctx.warning(f"{short} – книга отклонена, {problem}")
                ctx.stats.received += cells
                ctx.stats.rejected += cells
                continue
            seen[code] = short

            rejected = [r for s in wb.sections.values() for r in s.rejected]
            for text in rejected[:20]:
                ctx.warning(f"{short} – значение отклонено, {text}")
            ctx.stats.received += cells + len(rejected)
            ctx.stats.rejected += len(rejected)

            conn.execute(
                """insert into core.form_submissions (year, territory_code, version_id, file_id, workbook_name, run_id)
                   values (%s, %s, %s, %s, %s, %s)
                   on conflict (year, territory_code) do update set version_id = excluded.version_id, file_id = excluded.file_id,
                       workbook_name = excluded.workbook_name, run_id = excluded.run_id, loaded_at = now()""",
                (year, code, version_id, file_id, short, ctx.run_id),
            )
            conn.execute("delete from stg.form_1pk_cells where file_id = %s and workbook_name = %s", (file_id, short))
            with conn.cursor().copy("""copy stg.form_1pk_cells (file_id, workbook_name, territory_code, year, section_code,
                                       row_no, col_no, value, run_id) from stdin""") as copy:
                for section in wb.sections.values():
                    for row_no, col_no, value in section.cells:
                        copy.write_row((file_id, short, code, year, section.code, row_no, col_no, value, ctx.run_id))
            with conn.cursor().copy("copy tmp_1pk (year, territory_code, section_code, row_no, col_no, value) from stdin") as copy:
                for section in wb.sections.values():
                    for row_no, col_no, value in section.cells:
                        copy.write_row((year, code, section.code, row_no, col_no, value))
            loaded += 1

        counts = conn.execute(
            """with up as (
                   insert into core.form_1pk_values (year, territory_code, section_code, row_no, col_no, value, version_id, first_run_id, last_run_id)
                   select year, territory_code, section_code, row_no, col_no, value, %(version)s, %(run)s, %(run)s from tmp_1pk
                   on conflict (year, territory_code, section_code, row_no, col_no) do update
                      set value = excluded.value, version_id = excluded.version_id, last_run_id = excluded.last_run_id
                    where (core.form_1pk_values.value, core.form_1pk_values.version_id) is distinct from (excluded.value, excluded.version_id)
                   returning (xmax = 0) as inserted)
               select count(*) filter (where inserted) as inserted, count(*) filter (where not inserted) as updated from up""",
            {"version": version_id, "run": ctx.run_id},
        ).fetchone()
        removed = conn.execute(
            """delete from core.form_1pk_values v
                where v.year = %s and v.territory_code in (select distinct territory_code from tmp_1pk)
                  and not exists (select 1 from tmp_1pk t where t.territory_code = v.territory_code and t.section_code = v.section_code
                                   and t.row_no = v.row_no and t.col_no = v.col_no)""",
            (year,),
        ).rowcount
        total = conn.execute("select count(*) as n from tmp_1pk").fetchone()["n"]
        ctx.stats.inserted += counts["inserted"]
        ctx.stats.updated += counts["updated"] + removed
        ctx.stats.unchanged += total - counts["inserted"] - counts["updated"]
        ctx.info(f"{year} – загружено книг {loaded} из {len(workbooks)}, значений {total}, из них новых {counts['inserted']}, "
                 f"изменённых {counts['updated']}, удалённых {removed}")
        missing = sorted(name for code, name in territories.names.items() if code not in seen)
        if len(workbooks) == 1 and "RU" in seen:
            ctx.info(f"{year} – свод опубликован только по Российской Федерации, без округов и субъектов")
        elif missing:
            ctx.info(f"{year} – в своде нет данных по территориям справочника ({', '.join(missing)})")
