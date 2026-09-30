"""Справочник показателей 1-ПК и соответствие «версия, раздел, строка, графа – показатель».

Показатели задаёт текущий бланк, код показателя – раздел, строка и графа (s2_1_r01_c03).
Ячейки прежних версий сопоставляются с ближайшей сопоставленной версией по подписям
(та же позиция, уникальная подпись, нижний уровень шапки графы). Ячейка без пары становится
отдельным показателем с годом версии в коде (s3_1_r15_c03_v2019). Ячейки «Х» показателей не имеют.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

DASHES = re.compile(r"[-‐‑–—]")
PARENS = re.compile(r"\([^)]*\)")
NON_WORD = re.compile(r"[^0-9a-zа-я]+")
UNITS = (  # признак единицы в подписи или наименовании
    ("тыс руб", "тыс. руб."), ("тысяча рублей", "тыс. руб."), ("кв м", "кв. м"), (", га", "га"), ("(место)", "мест"),
    ("мест)", "мест"), ("(штука)", "штук"), ("(ед)", "единиц"), (", ед", "единиц"), ("да – 1", "единиц"),
    ("(чел", "человек"), ("человек", "человек"), ("единиц", "единиц"),
)
OKEI = (("тысяча рублей", "тыс. руб."), ("квадратный метр", "кв. м"), ("человек", "человек"), ("единица", "единиц"),
        ("штука", "штук"), ("место", "мест"), ("га", "га"))


def norm(text: str | None) -> str:
    """Ключ сравнения подписей без регистра, «ё», скобок и переносов."""
    value = (text or "").lower().replace("ё", "е")
    value = PARENS.sub(" ", value)
    value = DASHES.sub("", value)
    value = NON_WORD.sub(" ", value)
    return " ".join(value.split())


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
    sections = {s for s, _ in target["rows"]} & {s for s, _ in reference["rows"]}
    for section in sections:
        row_map = _match_axis({n: norm(v) for (s, n), v in target["rows"].items() if s == section},
                              {n: norm(v) for (s, n), v in reference["rows"].items() if s == section})
        t_cols = {n: v for (s, n), v in target["cols"].items() if s == section}
        r_cols = {n: v for (s, n), v in reference["cols"].items() if s == section}
        col_map = _match_axis({n: norm(v) for n, v in t_cols.items()}, {n: norm(v) for n, v in r_cols.items()})
        for n, caption in t_cols.items():  # шапка поменяла уровни
            if n not in col_map and n in r_cols and n not in {m for m, _ in col_map.values()} \
                    and norm(leaf(caption)) and norm(leaf(caption)) == norm(leaf(r_cols[n])):
                col_map[n] = (n, "leaf")
        used = set()
        for cell in sorted(c for c in target["cells"] if c[0] == section):
            _, row_no, col_no = cell
            if row_no not in row_map or col_no not in col_map:
                continue
            (ref_row, row_how), (ref_col, col_how) = row_map[row_no], col_map[col_no]
            ref = (section, ref_row, ref_col)
            if ref not in reference["cells"] or ref in used:
                continue
            used.add(ref)
            how = "same" if row_how == col_how == "same" else ("leaf" if col_how == "leaf" else "label")
            result[cell] = (ref, how)
    return result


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
        if not mapped:
            for cell in target["cells"]:
                assignments[cell] = (indicator_code(*cell), "defined")
        else:
            reference = _nearest(mapped, version)
            ref = _structure(conn, reference["id"])
            ref_codes = {(r["section_code"], r["row_no"], r["col_no"]): r["indicator_code"] for r in conn.execute(
                "select section_code, row_no, col_no, indicator_code from core.pk_indicator_cells where version_id = %s",
                (reference["id"],))}
            ref["cells"] = set(ref_codes)
            matches = match_cells(target, ref)
            for cell in target["cells"]:
                if cell in matches:
                    ref_cell, how = matches[cell]
                    assignments[cell] = (ref_codes[ref_cell], how)
                else:
                    assignments[cell] = (indicator_code(*cell, year=version["valid_from_year"]), "new")
        for (section, row_no, col_no), (code, how) in sorted(assignments.items()):
            if how in ("defined", "new"):
                s = target["sections"][section]
                row_name, caption = target["rows"][(section, row_no)], target["cols"][(section, col_no)]
                conn.execute(
                    """insert into core.pk_indicators (code, section_code, row_no, col_no, defined_version_id, section_title,
                                                       row_name, col_caption, name, unit)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (code) do nothing""",
                    (code, section, row_no, col_no, version["id"], s["title"], row_name, caption,
                     short_name(row_name, caption), resolve_unit(s["units"], row_name, caption)))
            conn.execute(
                """insert into core.pk_indicator_cells (version_id, section_code, row_no, col_no, indicator_code, match_method)
                   values (%s, %s, %s, %s, %s, %s) on conflict do nothing""",
                (version["id"], section, row_no, col_no, code, how))
            counter[how] += 1
        stats[version["id"]] = counter
        mapped.append(version)
    return stats


def _nearest(mapped: list[dict], version: dict) -> dict:
    """Опорная версия – ближайшая более новая, иначе самая новая из более старых."""
    newer = [v for v in mapped if v["valid_from_year"] > version["valid_to_year"]]
    if newer:
        return min(newer, key=lambda v: v["valid_from_year"])
    return max(mapped, key=lambda v: v["valid_to_year"])
