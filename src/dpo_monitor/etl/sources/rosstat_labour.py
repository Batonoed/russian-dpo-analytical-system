"""Росстат, рынок труда по субъектам с 2017 года (скользящие средние за три месяца, листы 3 и 4 книг).

Период показателя – последний месяц окна. Сайт подписан сертификатом Минцифры, он поставляется
с программой и применяется только для этого источника. Параметр force – разобрать книгу повторно.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from io import BytesIO

from openpyxl import load_workbook

from dpo_monitor import paths
from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunContext, Source
from dpo_monitor.etl.http import SourceUnavailable, not_a_file, problem_kind
from dpo_monitor.etl.territories import TerritoryIndex

PAGE_URL = "https://rosstat.gov.ru/labour_force"
STORAGE_URL = "https://rosstat.gov.ru/storage/mediabank/{file}"
CA_BUNDLE = "russian_trusted_ca.pem"
HEADER_ROW = 5
MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "май": 5, "мая": 5, "июн": 6, "июл": 7,
          "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}


MISSING_STATUSES = (404, 410)


def file_key(name: str) -> str:
    """Ключ имени книги без учёта «-» и «_» – Росстат переименовал trud_2_15-72.xlsx в trud-2_15-72.xlsx."""
    return re.sub(r"[-_]", "", name.lower())


def name_variants(file_name: str) -> list[str]:
    """Имя из справочника и то же имя с другим разделителем после первого слова."""
    match = re.match(r"([A-Za-z]+)([-_])(.+)", file_name)
    if not match:
        return [file_name]
    other = "-" if match.group(2) == "_" else "_"
    return [file_name, f"{match.group(1)}{other}{match.group(3)}"]


def candidate_urls(file_name: str, links: dict[str, str]) -> list[str]:
    """Сначала ссылка со страницы раздела, затем прямые адреса хранилища."""
    urls = [links.get(file_key(file_name))] + [STORAGE_URL.format(file=name) for name in name_variants(file_name)]
    return list(dict.fromkeys(url for url in urls if url))


def parse_period(label) -> date | None:
    """Заголовок окна «ноябрь 2016 - январь 2017» → 2017-01-01."""
    text = str(label or "").lower().replace("\n", " ")
    tail = text.split("-")[-1]
    month = next((m for key, m in MONTHS.items() if key in tail), None)
    years = re.findall(r"(20\d\d)", text)
    return date(int(years[-1]), month, 1) if month and years else None


# «в том числе: Ненецкий автономный округ» – это сам округ
NAME_PREFIX = re.compile(r"^\s*(в\s+том\s+числе|из\s+них)\s*:?\s*", re.IGNORECASE)
# Промежуточные итоги «без авт. округа» дублируют суммы и не загружаются
PARTIAL_TOTAL = re.compile(r"\bбез\s+авт", re.IGNORECASE)


def clean_name(name: str) -> str | None:
    """Название территории или None для промежуточного итога."""
    text = NAME_PREFIX.sub("", " ".join(name.split()))
    return None if PARTIAL_TOTAL.search(text) else text


def parse_sheet(workbook, sheet_name: str) -> tuple[list[tuple[str, date, float]], list[str]]:
    """Значения по названиям территорий и нераспознанные строки."""
    sheet = workbook[sheet_name]
    rows = list(sheet.iter_rows(values_only=True))
    if len(rows) < HEADER_ROW:
        return [], []
    periods = [parse_period(cell) for cell in rows[HEADER_ROW - 1]]
    values, skipped = [], []
    for row in rows[HEADER_ROW:]:
        if not isinstance(row[0], str) or not row[0].strip():
            continue
        name = clean_name(row[0])
        if name is None:
            skipped.append(" ".join(row[0].split()))
            continue
        found = [(name, period, float(cell)) for period, cell in zip(periods, row)
                 if period is not None and isinstance(cell, (int, float))]
        if found:
            values.extend(found)
        else:
            skipped.append(" ".join(row[0].split()))
    return values, skipped


class RosstatLabourSource(Source):
    code = "rosstat_labour"
    name = "Рынок труда (Росстат)"
    description = "Безработица и занятость по регионам с 2017 г."
    notes = ("Численность и уровень безработицы и занятости по субъектам, федеральным округам и РФ с 2017 года "
             "(скользящие средние за три месяца). Второй целевой ряд прогноза. Периодичность: ежемесячно "
             "(публикация около 20-го числа за предыдущие месяцы).")
    access_method = "file"
    data_format = "xlsx"
    update_frequency = "Ежемесячно"
    default_schedule = "0 8 5 * *"

    def run(self, ctx: RunContext) -> None:
        ctx.use_ca_bundle(paths.certs_dir() / CA_BUNDLE)
        with connection("etl") as conn:
            indicators = conn.execute(
                "select code, name, unit, source_file, source_sheet from core.labour_indicators order by code").fetchall()
        by_file: dict[str, list[dict]] = {}
        for indicator in indicators:
            by_file.setdefault(indicator["source_file"], []).append(indicator)

        links = self._page_links(ctx)
        failed, kinds = [], set()
        for file_name, file_indicators in by_file.items():
            try:
                self._load_file(ctx, file_name, file_indicators, candidate_urls(file_name, links),
                                force=bool(ctx.params.get("force")))
            except SourceUnavailable as exc:
                # Книги независимы, недоступность одной не мешает загрузить другую
                ctx.warning(str(exc))
                failed.append(file_name)
                kinds.add(exc.kind)
        if failed:
            with connection("etl") as conn:
                latest = conn.execute("select max(period) as p from core.labour_values").fetchone()["p"]
            have = f"Данные рынка труда в системе есть по {latest:%m.%Y}" if latest else "Данных рынка труда в системе нет"
            raise SourceUnavailable(f"Не загружены книги {', '.join(failed)}, подробности в журнале выше. {have}. "
                                    "Повторите загрузку позже", kind=kinds.pop() if len(kinds) == 1 else "unavailable")

    def _page_links(self, ctx: RunContext) -> dict[str, str]:
        """Ссылки на книги со страницы раздела по ключу file_key, имена файлов меняются."""
        try:
            page = ctx.http.get(PAGE_URL)
        except Exception as exc:  # noqa: BLE001 – без страницы работают прямые ссылки
            ctx.warning(f"Страница раздела недоступна ({type(exc).__name__}), используются прямые ссылки. {exc}")
            return {}
        links = {}
        for href in re.findall(r'href="([^"]+\.xlsx?)"', page.text):
            links.setdefault(file_key(href.rsplit("/", 1)[-1]),
                             href if href.startswith("http") else "https://rosstat.gov.ru" + href)
        return links

    def _download(self, ctx: RunContext, file_name: str, urls: list[str]) -> tuple[str, bytes]:
        """Первый адрес, по которому есть файл. Ответ «нет такого файла» ведёт к следующему адресу,
        остальные ошибки (недоступность сайта, заглушка вместо книги) прерывают загрузку книги."""
        missing = []
        for url in urls:
            try:
                response = ctx.http.get(url, expect_size=True)
            except SourceUnavailable as exc:
                if exc.status not in MISSING_STATUSES:
                    raise
                missing.append(url)
                continue
            problem = not_a_file(response, file_name)
            if problem:
                raise SourceUnavailable(f"{problem}. Повторите загрузку позже", kind=problem_kind(response))
            actual = url.rsplit("/", 1)[-1]
            if actual.lower() != file_name.lower():
                ctx.info(f"{file_name} – на сайте книга называется {actual}")
            return url, response.content
        raise SourceUnavailable(f"{file_name} – книги нет на сайте Росстата, адреса {', '.join(missing)} отвечают "
                                f"HTTP 404. Росстат мог убрать или переименовать книгу, страница раздела {PAGE_URL}",
                                status=404)

    def _load_file(self, ctx: RunContext, file_name: str, indicators: list[dict], urls: list[str], force: bool) -> None:
        url, content = self._download(ctx, file_name, urls)
        sha = hashlib.sha256(content).hexdigest()
        ctx.info(f"{file_name} – скачан, {len(content) / 1_048_576:.1f} МБ, SHA-256 {sha[:12]}…")

        with connection("etl") as conn:
            existing = conn.execute("select id from raw.files where source_code = %s and sha256 = %s",
                                    (self.code, sha)).fetchone()
            loaded = existing and conn.execute(
                "select 1 from core.labour_values where indicator_code = %s limit 1", (indicators[0]["code"],)).fetchone()
        if loaded and not force:
            ctx.info(f"{file_name} – файл не изменился с прошлой загрузки, пропуск")
            return

        storage = paths.runtime_root() / "files" / self.code
        storage.mkdir(parents=True, exist_ok=True)
        stored = storage / f"{file_name.rsplit('.', 1)[0]}_{sha[:16]}.xlsx"
        if not stored.exists():
            stored.write_bytes(content)

        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
        with connection("etl") as conn:
            file_id = existing["id"] if existing else conn.execute(
                """insert into raw.files (source_code, run_id, url, file_name, period_label, sha256, size_bytes, storage_path)
                   values (%s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (self.code, ctx.run_id, url, file_name, None, sha, len(content),
                 str(stored.relative_to(paths.runtime_root())))).fetchone()["id"]
            territories = TerritoryIndex(conn)
            for indicator in indicators:
                self._write_indicator(ctx, conn, workbook, indicator, territories)
            latest = conn.execute("select max(period) as p from core.labour_values").fetchone()["p"]
            if latest:
                ctx.set_watermark(conn, latest.isoformat())
        ctx.check_cancelled()

    def _write_indicator(self, ctx: RunContext, conn, workbook, indicator: dict, territories: TerritoryIndex) -> None:
        if indicator["source_sheet"] not in workbook.sheetnames:
            ctx.warning(f"{indicator['code']} – лист «{indicator['source_sheet']}» в книге не найден")
            return
        values, skipped = parse_sheet(workbook, indicator["source_sheet"])
        inserted = updated = unchanged = rejected = 0
        unknown = set()
        for name, period, value in values:
            code = territories.resolve_name(name)
            if not code:
                unknown.add(name)
                rejected += 1
                continue
            result = conn.execute(
                """insert into core.labour_values (indicator_code, territory_code, period, value, last_run_id)
                   values (%s, %s, %s, %s, %s)
                   on conflict (indicator_code, territory_code, period) do update
                       set value = excluded.value, last_run_id = excluded.last_run_id
                     where core.labour_values.value is distinct from excluded.value
                   returning (xmax = 0) as inserted""",
                (indicator["code"], code, period, value, ctx.run_id)).fetchone()
            if result is None:
                unchanged += 1
            elif result["inserted"]:
                inserted += 1
            else:
                updated += 1
        ctx.stats.received += len(values)
        ctx.stats.inserted += inserted
        ctx.stats.updated += updated
        ctx.stats.unchanged += unchanged
        ctx.stats.rejected += rejected
        periods = {period for _, period, _ in values}
        ctx.info(f"{indicator['code']} – значений {len(values)}, месяцев {len(periods)}"
                 + (f", период {min(periods)}…{max(periods)}" if periods else "")
                 + f"; новых {inserted}, изменённых {updated}, без изменений {unchanged}")
        partial = [name for name in skipped if PARTIAL_TOTAL.search(name)]
        if partial:
            ctx.info(f"{indicator['code']} – промежуточные итоги не загружаются, они дублируют область и округа. "
                     + ", ".join(partial))
        if unknown:
            ctx.warning(f"{indicator['code']} – строки не сопоставлены со справочником территорий ({len(unknown)}). "
                        + ", ".join(sorted(unknown)[:10]))
