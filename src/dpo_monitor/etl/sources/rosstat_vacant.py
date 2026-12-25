"""ЕМИСС, показатель 57768: требуемые работники на вакантные рабочие места по субъектам и разделам ОКВЭД.

Срез на конец квартала (форма П-4, без субъектов малого предпринимательства). Нужен для обеспеченности
обучением с поправкой на охват портала (mart.training_coverage_adj). Период значения – первый день квартала.
Параметр years – список лет, без него загружаются четыре последних года.
"""
from __future__ import annotations

import json
import re
from datetime import date

from dpo_monitor.db.pool import connection
from dpo_monitor.etl.base import RunContext, Source
from dpo_monitor.etl.http import SourceUnavailable
from dpo_monitor.etl.territories import TerritoryIndex

INDICATOR = "57768"
PAGE_URL = f"https://www.fedstat.ru/indicator/{INDICATOR}"
GRID_URL = f"https://www.fedstat.ru/indicator/dataGrid.do?id={INDICATOR}"
# Измерения показателя
INDICATOR_DIM, UNIT, YEAR, PERIOD, OKVED, OKATO = "0", "30611", "3", "33560", "57940", "57831"
QUARTERS = {"I квартал": 1, "II квартал": 4, "III квартал": 7, "IV квартал": 10}
# Обеспеченность сравнивает обучение за три последних года 1-ПК с вакантными местами за те же годы.
# Свод выходит за прошлый год, поэтому нужны ещё три года до текущего
YEARS = 4
SECTIONS = 21
FIRST_ROW = 2  # строка раздела A в бланке 1-ПК
# Опорные разделы для проверки порядка классификатора: номер от начала → слово в названии
ANCHORS = {0: "СЕЛЬСКОЕ", 5: "СТРОИТЕЛЬСТВО", 15: "ОБРАЗОВАНИЕ", 16: "ЗДРАВООХРАНЕНИЯ", 20: "ЭКСТЕРРИТОРИАЛЬНЫХ"}

# Субъект с автономными округами показан дважды, в своде 1-ПК округа отдельны
WITHOUT_DISTRICTS = {"Архангельская область": "Архангельская область (кроме",
                     "Тюменская область": "Тюменская область (кроме"}
NOISE = re.compile(r"\(.*?\)|столица российской федерации|город федерального значения", re.IGNORECASE)


def parse_filters(page: str) -> dict:
    """Измерения показателя из объекта filters в скрипте страницы (JavaScript, не JSON)."""
    start = page.find("filters:")
    if start < 0:
        raise SourceUnavailable("На странице показателя ЕМИСС нет описания измерений", kind="format")
    start = page.index("{", start)
    depth, quote, end = 0, False, None
    for i in range(start, len(page)):
        ch = page[i]
        if ch == "'" and page[i - 1] != "\\":
            quote = not quote
        elif not quote and ch == "{":
            depth += 1
        elif not quote and ch == "}":
            depth -= 1
            if not depth:
                end = i + 1
                break
    text = page[start:end]
    # Строки в апострофах → строки JSON, ключи без кавычек → с кавычками, лишние запятые убираются
    parts = re.split(r"('(?:[^'\\]|\\.)*')", text)
    for i, part in enumerate(parts):
        if i % 2:
            parts[i] = '"' + part[1:-1].replace("\\'", "'").replace('"', '\\"') + '"'
        else:
            parts[i] = re.sub(r"([A-Za-z_0-9]+)(\s*):", r'"\1"\2:', part)
    try:
        return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(parts)))
    except ValueError as exc:
        raise SourceUnavailable(f"Описание измерений на странице ЕМИСС не разобрано ({exc})", kind="format") from exc


def load_years(available: list[int], chosen: list | None) -> list[int]:
    """Годы загрузки, без выбора – YEARS последних."""
    if not chosen:
        return available[-YEARS:]
    years = [int(year) for year in chosen]
    if unknown := [year for year in years if year not in available]:
        raise SourceUnavailable(f"В ЕМИСС нет данных за {', '.join(map(str, unknown))}, "
                                f"есть {available[0]}–{available[-1]}", kind="params")
    return years


def section_rows(filters: dict) -> dict[str, tuple[int, str]]:
    """Код значения ОКВЭД → (строка 1-ПК, название). Разделы записаны прописными буквами в порядке A–U."""
    found = [(code, value["title"]) for code, value in filters[OKVED]["values"].items() if value["title"].isupper()]
    if len(found) != SECTIONS or any(word not in found[i][1] for i, word in ANCHORS.items()):
        raise SourceUnavailable(f"Разделы ОКВЭД на странице ЕМИСС не опознаны (найдено {len(found)})", kind="format")
    return {code: (FIRST_ROW + i, title) for i, (code, title) in enumerate(found)}


def request_form(filters: dict, years: list[int], sections: dict[str, tuple[int, str]]) -> list[tuple[str, str]]:
    selected = [f"{INDICATOR_DIM}_{INDICATOR}"] + [f"{UNIT}_{code}" for code in filters[UNIT]["values"]]
    selected += [f"{YEAR}_{year}" for year in years]
    selected += [f"{PERIOD}_{code}" for code in filters[PERIOD]["values"]]
    selected += [f"{OKVED}_{code}" for code in sections] + [f"{OKATO}_{code}" for code in filters[OKATO]["values"]]
    return ([("lineObjectIds", code) for code in (INDICATOR_DIM, UNIT, OKATO, OKVED)]
            + [("columnObjectIds", code) for code in (YEAR, PERIOD)]
            + [("selectedFilterIds", code) for code in selected])


def resolve_territory(name: str, territories) -> str | None:
    """Код территории. None для округов в прежнем составе, вариантов итога и повторов субъекта."""
    if name in WITHOUT_DISTRICTS or "(до " in name or "без учета" in name or "с учетом" in name:
        return None
    text = " ".join(NOISE.sub(" ", name).split())
    # С пояснением в скобках («Саха (Якутия)»), без него («Адыгея (Адыгея)»), без части после тире
    return (territories.resolve_name(name) or territories.resolve_name(text)
            or territories.resolve_name(re.split(r"\s+[–—-]\s+", text)[0]))


def parse_grid(payload: dict, filters: dict, sections: dict[str, tuple[int, str]]) -> list[tuple[str, int, date, float]]:
    """Значения (название территории, строка 1-ПК, первый день квартала, число работников)."""
    quarters = {code: QUARTERS.get(value["title"]) for code, value in filters[PERIOD]["values"].items()}
    rows_by_title = {title: row for row, title in sections.values()}
    values = []
    for record in payload["results"]:
        row_no = rows_by_title.get(record.get(f"dim{OKVED}"))
        if row_no is None:
            continue
        for key, value in record.items():
            match = re.match(r"dim(\d{4})_(\d+)", key)
            if match and value not in (None, "") and quarters.get(match.group(2)):
                number = re.sub(r"\s", "", str(value)).replace(",", ".")
                values.append((record[f"dim{OKATO}"], row_no, date(int(match.group(1)), quarters[match.group(2)], 1),
                               float(number)))
    return values


class RosstatVacantSource(Source):
    code = "rosstat_vacant"
    name = "Вакантные места (ЕМИСС)"
    description = "Требуемые работники по субъектам и разделам ОКВЭД."
    notes = ("Численность требуемых работников на вакантные рабочие места на конец квартала по субъектам и разделам "
             "ОКВЭД (показатель ЕМИСС 57768, без малого бизнеса). По ней в обеспеченности обучением учитывается разный "
             "охват субъектов порталом «Работа России». Обновляется ежеквартально.")
    access_method = "api"
    data_format = "json"
    update_frequency = "Ежеквартально"
    default_schedule = "0 9 10 * *"
    light_marts = False  # вакантные места входят в обеспеченность с поправкой на охват портала

    def run(self, ctx: RunContext) -> None:
        page = ctx.http.get(PAGE_URL).text
        filters = parse_filters(page)
        sections = section_rows(filters)
        available = sorted(int(code) for code in filters[YEAR]["values"])
        years = load_years(available, ctx.params.get("years"))
        ctx.info(f"Показатель {INDICATOR}, годы {', '.join(map(str, years))}, разделов ОКВЭД {len(sections)}")
        response = ctx.http.post(GRID_URL, data=_form_dict(request_form(filters, years, sections)),
                                 headers={"X-Requested-With": "XMLHttpRequest", "Referer": PAGE_URL})
        try:
            values = parse_grid(response.json(), filters, sections)
        except (ValueError, KeyError) as exc:
            raise SourceUnavailable(f"Ответ ЕМИСС не разобран ({type(exc).__name__})", kind="format") from exc
        if not values:
            raise SourceUnavailable("ЕМИСС вернула пустую таблицу", kind="format")
        ctx.check_cancelled()
        self._save(ctx, response, years, values)

    def _save(self, ctx: RunContext, response, years: list[int], values: list[tuple]) -> None:
        inserted = updated = unchanged = 0
        skipped = set()
        with connection("etl") as conn:
            ctx.save_payload(conn, {"url": GRID_URL, "indicator": INDICATOR, "years": years}, response.text,
                             response.status_code, response.headers.get("content-type"))
            territories = TerritoryIndex(conn)
            for name, row_no, period, value in values:
                code = resolve_territory(name, territories)
                if code is None:
                    skipped.add(name)
                    continue
                result = conn.execute(
                    """insert into core.vacant_jobs (territory_code, okved_row_no, period, required_workers, last_run_id)
                       values (%s, %s, %s, %s, %s)
                       on conflict (territory_code, okved_row_no, period) do update
                           set required_workers = excluded.required_workers, last_run_id = excluded.last_run_id
                         where core.vacant_jobs.required_workers is distinct from excluded.required_workers
                       returning (xmax = 0) as inserted""", (code, row_no, period, value, ctx.run_id)).fetchone()
                if result is None:
                    unchanged += 1
                elif result["inserted"]:
                    inserted += 1
                else:
                    updated += 1
            latest = conn.execute("select max(period) as p from core.vacant_jobs").fetchone()["p"]
            if latest:
                ctx.set_watermark(conn, latest.isoformat())
        ctx.stats.received += inserted + updated + unchanged
        ctx.stats.inserted += inserted
        ctx.stats.updated += updated
        ctx.stats.unchanged += unchanged
        periods = sorted({period for _, _, period, _ in values})
        ctx.info(f"Кварталов {len(periods)}, с {periods[0]:%m.%Y} по {periods[-1]:%m.%Y}, новых значений {inserted}, "
                 f"изменённых {updated}, без изменений {unchanged}")
        unknown = {name for name in skipped if name not in WITHOUT_DISTRICTS
                   and not re.search(r"\(до |без учета|с учетом", name)}
        if unknown:
            ctx.warning(f"Территории не сопоставлены со справочником ({len(unknown)}). " + ", ".join(sorted(unknown)[:10]))


def _form_dict(pairs: list[tuple[str, str]]) -> dict[str, list[str]]:
    """httpx повторяет ключ для каждого значения списка."""
    form: dict[str, list[str]] = {}
    for key, value in pairs:
        form.setdefault(key, []).append(value)
    return form
