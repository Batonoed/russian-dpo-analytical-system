"""Справочник показателей 1-ПК и соответствие «версия, раздел, строка, графа – показатель».

Показатели задаёт текущий бланк, код показателя – раздел, строка и графа (s2_1_r01_c03).
Ячейки прежних версий сопоставляются с ближайшей сопоставленной версией по подписям
(та же позиция, уникальная подпись, нижний уровень шапки графы, подпись без «всего», «из них», «в том числе»).
Раздел с другим номером, но тем же названием считается тем же разделом. Ячейка без пары становится
отдельным показателем с годом версии в коде (s3_1_r15_c03_v2019). Ячейки «Х» показателей не имеют.
Ячейки, которые по подписям не сопоставить (в бланках 2014–2015 годов программы стоят в строках, часть
показателей 2016–2018 годов – в других разделах), сопоставлены экспертом (EXPERT_CELLS), ячейки одного
показателя складываются.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

DASHES = re.compile(r"[-‐‑–—]")
HYPHENATION = re.compile(r"(?<=[а-яa-z])[-‐‑–—]\s*(?=[а-яa-z])")
PARENS = re.compile(r"\([^)]*\)")
NON_WORD = re.compile(r"[^0-9a-zа-я]+")
UNITS = (  # признак единицы в подписи или наименовании
    ("тыс руб", "тыс. руб."), ("тысяча рублей", "тыс. руб."), ("кв м", "кв. м"), (", га", "га"), ("(место)", "мест"),
    ("мест)", "мест"), ("(штука)", "штук"), ("(ед)", "единиц"), (", ед", "единиц"), ("да – 1", "единиц"),
    ("(чел", "человек"), ("человек", "человек"), ("единиц", "единиц"),
)
TOTAL_WORDS = {"всего", "итого"}
# Средний год, средняя величина, код, доля не складываются по территориям. Средняя численность складывается
NON_ADDITIVE = re.compile(r"\bгод\w* (первоначальн|последн)|\bсредн(ий|яя)\b(?! численност)|процент|\bдол[яи]\b")
# Версия правил сопоставления. При смене соответствие прежних версий бланка пересобирается
CATALOG_VERSION = "5"

PREFIXES = ("из них", "из него", "из нее", "в том числе")
SECTION_NO = re.compile(r"^\s*\d+(\.\d+)*\.?\s*")

# Годы бланков, показатель, раздел, строка, графа и фрагменты наименования строки и подписи графы,
# по которым проверяется, что ячейка та самая
OLD = (2014, 2015)
PRINT = (2016, 2017, 2018)
EXPERT_CELLS = (
    (OLD, "s2_1_r01_c03", "2.1", 1, 3, "обученных в организации", "всего обучено"),
    (OLD, "s2_1_r01_c04", "2.1", 2, 3, "повысили квалификацию", "всего обучено"),
    (OLD, "s2_1_r01_c05", "2.1", 5, 3, "переподготовку от 250 до 500 часов", "всего обучено"),
    (OLD, "s2_1_r01_c05", "2.1", 8, 3, "переподготовку от 500 часов", "всего обучено"),
    (OLD, "s2_1_r01_c06", "2.1", 6, 3, "строка 05 с присвоением новой квалификации", "всего обучено"),
    (OLD, "s2_1_r01_c06", "2.1", 9, 3, "строка 08 с присвоением новой квалификации", "всего обучено"),
    (OLD, "s2_1_r01_c10", "2.1", 1, 12, "обученных в организации", "женщины"),
    (OLD, "s3_1_r01_c03", "5.1.1", 1, 3, "численность работников всего", "всего"),
    (OLD, "s3_1_r01_c04", "5.1.1", 1, 4, "численность работников всего", "высшее"),
    (OLD, "s3_1_r01_c05", "5.1.1", 1, 6, "численность работников всего", "доктора наук"),
    (OLD, "s3_1_r01_c06", "5.1.1", 1, 7, "численность работников всего", "кандидата наук"),
    (OLD, "s3_1_r01_c07", "5.1.1", 1, 8, "численность работников всего", "phd"),
    (OLD, "s3_1_r01_c08", "5.1.1", 1, 9, "численность работников всего", "профессора"),
    (OLD, "s3_1_r01_c09", "5.1.1", 1, 10, "численность работников всего", "доцента"),
    (OLD, "s3_1_r01_c10", "5.1.1", 1, 11, "численность работников всего", "специалистов среднего звена"),
    (OLD, "s3_1_r01_c11", "5.1.1", 1, 12, "численность работников всего", "квалифицированных рабочих"),
    (OLD, "s3_1_r01_c12", "5.1.1", 1, 13, "численность работников всего", "высшую"),
    (OLD, "s3_1_r01_c13", "5.1.1", 1, 14, "численность работников всего", "первую"),
    (OLD, "s3_1_r07_c03", "5.1.1", 8, 3, "преподавательский состав всего", "всего"),
    (OLD, "s3_3_1_r01_c03", "5.1.2", 1, 3, "внешних совместителей", "всего"),
    *((OLD, "s3_1_r01_c15", "5.3", 1, col, "численность работников всего", "женщины") for col in range(5, 24, 2)),
    # Тип организации, остальные типы сопоставляются по наименованию
    (OLD, "s1_1_r09_c03", "1.1", 5, 3, "иное юридическое лицо", ""),
    # Незанятые по направлению службы занятости (в 2016–2018 годах – «лица по направлению службы занятости»)
    (PRINT, "s2_1_r23_c03", "2.1", 27, 3, "лица по направлению службы занятости", "всего"),
    (PRINT, "s2_1_r23_c04", "2.1", 27, 4, "лица по направлению службы занятости", "повышения квалификации"),
    (PRINT, "s2_1_r23_c05", "2.1", 27, 7, "лица по направлению службы занятости", "профессиональной переподготовки"),
    # Среднегодовая численность обучающихся по ДПП – в 2018 году в справке раздела 6.3
    ((2018,), "s2_1_r32_c03", "6.3", 15, 3, "дополнительным профессиональным программам", ""),
)
OKEI = (("тысяча рублей", "тыс. руб."), ("квадратный метр", "кв. м"), ("человек", "человек"), ("единица", "единиц"),
        ("штука", "штук"), ("место", "мест"), ("га", "га"))


def norm(text: str | None) -> str:
    """Ключ сравнения подписей без регистра, «ё», скобок и переносов."""
    value = (text or "").lower().replace("ё", "е")
    value = PARENS.sub(" ", value)
    value = HYPHENATION.sub("", value)  # перенос внутри слова, а «25–29» остаётся двумя числами
    value = DASHES.sub(" ", value)
    value = NON_WORD.sub(" ", value)
    return " ".join(value.split())


def plain(text: str | None) -> str:
    """Как norm, но с текстом в скобках (для проверки экспертных ячеек)."""
    value = DASHES.sub("", (text or "").lower().replace("ё", "е"))
    return " ".join(NON_WORD.sub(" ", value).split())


def without_total(caption: str | None) -> str:
    """Подпись графы без нижнего уровня «всего»: «ПК / всего (сумма гр. 5–6)» – это «ПК»."""
    parts = (caption or "").split(" / ")
    if len(parts) > 1 and norm(parts[-1]) in TOTAL_WORDS:
        parts = parts[:-1]
    return norm(" / ".join(parts))


def loose(text: str | None) -> str:
    """Подпись без уровня «всего», без «всего» в конце и без «из них», «в том числе» в начале уровня:
    «ПП / из них: с присвоением квалификации» и «ПП / с присвоением квалификации» – одна графа."""
    parts = (text or "").split(" / ")
    if len(parts) > 1 and norm(parts[-1]) in TOTAL_WORDS:
        parts = parts[:-1]
    keys = []
    for part in parts:
        key = norm(part)
        for prefix in PREFIXES:
            if key.startswith(prefix + " "):
                key = key[len(prefix) + 1:]
        key = re.sub(r" (всего|итого)$", "", key)
        keys.append(key)
    return " ".join(k for k in keys if k)


def section_name(title: str | None, code: str) -> str:
    """Название раздела без номера и вышестоящих разделов, для сопоставления перенумерованных разделов."""
    parts = (title or "").split(" / ")
    own = next((p for p in parts if p.strip().startswith(code)), parts[-1] if parts else "")
    return norm(SECTION_NO.sub("", own))


def is_additive(row_name: str | None, caption: str | None) -> bool:
    return not NON_ADDITIVE.search(plain(f"{row_name or ''} {caption or ''}"))


def leaf(caption: str | None) -> str:
    """Нижний уровень подписи графы."""
    return (caption or "").rsplit(" / ", 1)[-1]


def indicator_code(section_code: str, row_no: int, col_no: int, year: int | None = None) -> str:
    code = f"s{section_code.replace('.', '_')}_r{row_no:02d}_c{col_no:02d}"
    return f"{code}_v{year}" if year else code


def short_name(row_name: str, caption: str) -> str:
    row = PARENS.sub("", row_name).strip(" :;")
    parts = caption.split(" / ")
    return f"{' '.join(row.split())} / {' / '.join(parts[-2:])}" if caption else row


def resolve_unit(section_units: str | None, row_name: str, caption: str) -> str:
    """Единица при показателе важнее единиц раздела."""
    for text in (caption.lower(), row_name.lower()):
        for marker, unit in UNITS:
            if marker in text:
                return unit
    found = [unit for name, unit in OKEI if name in (section_units or "").lower()]
    # Разделы без ОКЕИ (да – 1, нет – 0) в сводах считают организации
    return found[0] if found else "единиц"


def match_cells(target: dict, reference: dict) -> dict[tuple[str, int, int], tuple[tuple[str, int, int], str]]:
    """Сопоставляет поля ввода целевой версии с опорной. Возвращает ячейку опоры и способ (same, label, leaf)."""
    result = {}
    for section, ref_section in _match_sections(target, reference).items():
        t_rows = {n: v for (s, n), v in target["rows"].items() if s == section}
        r_rows = {n: v for (s, n), v in reference["rows"].items() if s == ref_section}
        row_map = _match_axis({n: norm(v) for n, v in t_rows.items()}, {n: norm(v) for n, v in r_rows.items()})
        _match_loose(row_map, t_rows, r_rows)
        t_cols = {n: v for (s, n), v in target["cols"].items() if s == section}
        r_cols = {n: v for (s, n), v in reference["cols"].items() if s == ref_section}
        col_map = _match_axis({n: norm(v) for n, v in t_cols.items()}, {n: norm(v) for n, v in r_cols.items()})
        for n, caption in t_cols.items():  # шапка поменяла уровни
            if n not in col_map and n in r_cols and n not in {m for m, _ in col_map.values()} \
                    and norm(leaf(caption)) and norm(leaf(caption)) == norm(leaf(r_cols[n])):
                col_map[n] = (n, "leaf")
        _match_loose(col_map, t_cols, r_cols)
        if len(t_cols) == len(r_cols) == 1 and not col_map:  # одна графа («да – 1, нет – 0», «код»)
            col_map[next(iter(t_cols))] = (next(iter(r_cols)), "label")
        used = set()
        for cell in sorted(c for c in target["cells"] if c[0] == section):
            _, row_no, col_no = cell
            if row_no not in row_map or col_no not in col_map:
                continue
            (ref_row, row_how), (ref_col, col_how) = row_map[row_no], col_map[col_no]
            ref = (ref_section, ref_row, ref_col)
            if ref not in reference["cells"] or ref in used:
                continue
            used.add(ref)
            how = "same" if row_how == col_how == "same" and section == ref_section else \
                ("leaf" if col_how == "leaf" else "label")
            result[cell] = (ref, how)
    return result


def _match_sections(target: dict, reference: dict) -> dict[str, str]:
    """Раздел с тем же номером, а если в опорной версии под этим номером другой раздел – раздел с тем же
    названием (возраст слушателей – 2.5 в бланках 2016–2018 годов, 2.4 с 2019 года)."""
    t_codes = {s for s, _ in target["rows"]}
    r_codes = {s for s, _ in reference["rows"]}
    t_titles = target.get("sections") or {}
    r_titles = reference.get("sections") or {}
    t_names = {s: section_name((t_titles.get(s) or {}).get("title"), s) for s in t_codes}
    r_names = {s: section_name((r_titles.get(s) or {}).get("title"), s) for s in r_codes}
    by_name = Counter(r_names.values())
    pairs = {}
    for s in sorted(t_codes):
        name = t_names[s]
        same_code = s in r_codes and (not name or not r_names[s] or r_names[s] == name)
        if same_code:
            pairs[s] = s
            continue
        renamed = [r for r in r_codes if name and r_names[r] == name and by_name[name] == 1]
        if renamed:
            pairs[s] = renamed[0]
        elif s in r_codes:
            pairs[s] = s
    # Раздел опоры не может достаться двум разделам цели, номер совпадает – приоритет
    owners = Counter(pairs.values())
    return {s: r for s, r in pairs.items() if owners[r] == 1 or s == r}


def _match_loose(mapping: dict[int, tuple[int, str]], target: dict[int, str], reference: dict[int, str]) -> None:
    """Дополняет соответствие по подписи без «всего», «из них», «в том числе», уникальной в обеих версиях."""
    t_keys = Counter(loose(v) for v in target.values())
    r_keys = Counter(loose(v) for v in reference.values())
    taken = {m for m, _ in mapping.values()}
    for n, text in target.items():
        key = loose(text)
        if n in mapping or not key or t_keys[key] != 1 or r_keys[key] != 1:
            continue
        candidate = next(m for m, v in reference.items() if loose(v) == key)
        if candidate not in taken:
            mapping[n] = (candidate, "label")
            taken.add(candidate)


def _match_axis(target: dict[int, str], reference: dict[int, str]) -> dict[int, tuple[int, str]]:
    """Сначала та же позиция и наименование, затем наименование, уникальное в обеих версиях."""
    result = {n: (n, "same") for n, key in target.items() if key and reference.get(n) == key}
    taken = {m for m, _ in result.values()}
    t_keys, r_keys = Counter(target.values()), Counter(reference.values())
    r_by_key = defaultdict(list)
    for n, key in reference.items():
        r_by_key[key].append(n)
    for n, key in target.items():
        if n in result or not key or t_keys[key] != 1 or r_keys[key] != 1:
            continue
        candidate = r_by_key[key][0]
        if candidate not in taken:
            result[n] = (candidate, "label")
            taken.add(candidate)
    return result


def _structure(conn, version_id: int) -> dict:
    rows = {(r["section_code"], r["row_no"]): r["name"] for r in conn.execute(
        "select section_code, row_no, name from core.form_rows where version_id = %s", (version_id,))}
    cols = {(r["section_code"], r["col_no"]): r["caption"] for r in conn.execute(
        "select section_code, col_no, caption from core.form_columns where version_id = %s", (version_id,))}
    cells = {(r["section_code"], r["row_no"], r["col_no"]) for r in conn.execute(
        "select section_code, row_no, col_no from core.form_cells where version_id = %s and is_input", (version_id,))}
    sections = {r["section_code"]: r for r in conn.execute(
        "select section_code, title, units from core.form_sections where version_id = %s", (version_id,))}
    return {"rows": rows, "cols": cols, "cells": cells, "sections": sections}


def expert_cells(structure: dict, year: int, known_codes: set[str]) -> dict[tuple[str, int, int], str]:
    """Экспертные ячейки версии. Ячейка, чьи наименование строки или подпись графы не совпали, пропускается."""
    result = {}
    for years, code, section, row_no, col_no, row_part, col_part in EXPERT_CELLS:
        cell = (section, row_no, col_no)
        if year in years and code in known_codes and cell in structure["cells"] \
                and row_part in plain(structure["rows"].get((section, row_no))) \
                and col_part in plain(structure["cols"].get((section, col_no))):
            result[cell] = code
    return result


def sync_catalog(conn) -> dict[int, Counter]:
    """Сопоставляет версии бланка, у которых ещё нет соответствия. Версии без разметки ячеек пропускаются."""
    versions = conn.execute(
        """select id, valid_from_year, valid_to_year,
                  exists (select 1 from core.form_cells c where c.version_id = v.id) as has_cells,
                  exists (select 1 from core.pk_indicator_cells m where m.version_id = v.id) as mapped
             from core.form_versions v order by valid_to_year desc, valid_from_year desc, id desc""").fetchall()
    mapped = [v for v in versions if v["mapped"]]
    stats: dict[int, Counter] = {}
    for version in versions:
        if version["mapped"] or not version["has_cells"]:
            continue
        target = _structure(conn, version["id"])
        counter: Counter = Counter()
        assignments: dict[tuple[str, int, int], tuple[str, str]] = {}
        if mapped:
            known = {r["code"] for r in conn.execute("select code from core.pk_indicators")}
            for cell, code in expert_cells(target, version["valid_from_year"], known).items():
                assignments[cell] = (code, "expert")
        if not mapped:
            for cell in target["cells"]:
                assignments[cell] = (indicator_code(*cell), "defined")
        else:
            reference = _nearest(mapped, version)
            ref = _structure(conn, reference["id"])
            ref_rows = conn.execute(
                """select section_code, row_no, col_no, indicator_code, match_method from core.pk_indicator_cells
                    where version_id = %s""", (reference["id"],)).fetchall()
            ref_codes = {(r["section_code"], r["row_no"], r["col_no"]): r["indicator_code"] for r in ref_rows}
            ref_expert = {(r["section_code"], r["row_no"], r["col_no"]) for r in ref_rows if r["match_method"] == "expert"}
            ref["cells"] = set(ref_codes)
            matches = match_cells(target, ref)
            expert_codes = {code for code, how in assignments.values()}
            for cell in target["cells"]:
                if cell in assignments:
                    continue
                if cell in matches and ref_codes[matches[cell][0]] not in expert_codes:
                    ref_cell, how = matches[cell]
                    # Пара экспертной ячейки тоже экспертная, у показателя может быть несколько ячеек
                    assignments[cell] = (ref_codes[ref_cell], "expert" if ref_cell in ref_expert else how)
                else:
                    assignments[cell] = (indicator_code(*cell, year=version["valid_from_year"]), "new")
        for (section, row_no, col_no), (code, how) in sorted(assignments.items()):
            if how in ("defined", "new"):
                s = target["sections"][section]
                row_name, caption = target["rows"][(section, row_no)], target["cols"][(section, col_no)]
                conn.execute(
                    """insert into core.pk_indicators (code, section_code, row_no, col_no, defined_version_id, section_title,
                                                       row_name, col_caption, name, unit, is_additive)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (code) do nothing""",
                    (code, section, row_no, col_no, version["id"], s["title"], row_name, caption,
                     short_name(row_name, caption), resolve_unit(s["units"], row_name, caption), is_additive(row_name, caption)))
            conn.execute(
                """insert into core.pk_indicator_cells (version_id, section_code, row_no, col_no, indicator_code, match_method)
                   values (%s, %s, %s, %s, %s, %s) on conflict do nothing""",
                (version["id"], section, row_no, col_no, code, how))
            counter[how] += 1
        stats[version["id"]] = counter
        mapped.append(version)
    # Справочник, построенный до признака складываемости, тоже получает его
    flags = [(r["code"], is_additive(r["row_name"], r["col_caption"])) for r in conn.execute(
        "select code, row_name, col_caption, is_additive from core.pk_indicators").fetchall()
        if r["is_additive"] != is_additive(r["row_name"], r["col_caption"])]
    if flags:
        with conn.cursor() as cur:
            cur.executemany("update core.pk_indicators set is_additive = %s where code = %s", [(a, c) for c, a in flags])
    if mapped:
        conn.execute(
            """insert into meta.classifier_versions (code, version, applied_at, records)
               values ('pk_catalog', %s, now(), (select count(*) from core.pk_indicators))
               on conflict (code) do update set version = excluded.version, applied_at = excluded.applied_at,
                                                records = excluded.records""", (CATALOG_VERSION,))
    return stats


def catalog_outdated(conn) -> bool:
    """Соответствие построено прежними правилами сопоставления."""
    if not conn.execute("select exists (select 1 from core.pk_indicator_cells) as e").fetchone()["e"]:
        return False
    row = conn.execute("select version from meta.classifier_versions where code = 'pk_catalog'").fetchone()
    return row is None or row["version"] != CATALOG_VERSION


def needs_rebuild(conn, version_id: int) -> bool:
    """Несопоставленная версия встаёт между сопоставленными. Более старые версии сопоставлены через её голову,
    поэтому соответствие пересобирается, чтобы итог не зависел от порядка загрузки годов."""
    return bool(conn.execute(
        """select 1 from core.form_versions v, core.form_versions w
            where v.id = %s and not exists (select 1 from core.pk_indicator_cells m where m.version_id = v.id)
              and w.valid_to_year < v.valid_from_year
              and exists (select 1 from core.pk_indicator_cells m where m.version_id = w.id)
            limit 1""", (version_id,)).fetchone())


def reset_catalog(conn) -> None:
    """Удаляет соответствие и показатели всех версий, кроме версии, задавшей справочник."""
    defining = conn.execute("select version_id from core.pk_indicator_cells where match_method = 'defined' limit 1").fetchone()
    if defining is None:
        return
    conn.execute("delete from core.pk_indicator_cells where version_id <> %s", (defining["version_id"],))
    conn.execute("delete from core.pk_indicators where defined_version_id <> %s", (defining["version_id"],))


def _nearest(mapped: list[dict], version: dict) -> dict:
    """Опорная версия – ближайшая более новая, иначе самая новая из более старых."""
    newer = [v for v in mapped if v["valid_from_year"] > version["valid_to_year"]]
    if newer:
        return min(newer, key=lambda v: v["valid_from_year"])
    return max(mapped, key=lambda v: v["valid_to_year"])
