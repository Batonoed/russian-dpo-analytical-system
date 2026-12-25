"""Независимая выборка вакансий за период для слепой разметки. Тексты берутся у работающей системы.

Четыре слоя. С признаком ДПО: медицинские должности и остальные. Без признака: вакансии со словами об обучении,
документах или квалификации (там возможен пропуск) и все прочие. Доля вакансий с такими словами оценивается
по случайным текстам, поэтому выгружать все тексты не нужно.

DPO_LOGIN и DPO_PASSWORD – учётная запись инженера данных.
python tools/dpo_marker_validation/make_window_sample.py round4 2026-09-19 2026-12-18
"""
from __future__ import annotations

import csv
import io
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_sample import ROOT, write_workbook  # noqa: E402

BASE_URL = os.environ.get("DPO_URL", "http://127.0.0.1:8000")
SEED = 20261225
SIZES = {"F_медицинские": 20, "F_прочие": 70, "N_слова": 170, "N_без_слов": 20}
FIRST_PHASE = 6000
# Субъекты без сводов формы № 1-ПК и территории вне перечня субъектов
WITHOUT_1PK = {"90", "93", "94", "95", "99", "9901", "9999", ""}
# Требование ДПО нельзя назвать, не употребив хотя бы одно из этих слов. Исключение – медицинские должности
WORDS = re.compile(
    r"обучени|\bкурс(?:ы|ов|ах|ам|ами)?\b|сертиф|удостовер|аттест|допуск|квалиф|свидетельств|аккред|корочк|лиценз|"
    r"стажир|переподготовк|переобуч|диплом|\bдпо\b|дополнительн\w*\s+(?:\w+\s+){0,2}образован|"
    r"программ\w*\s+(?:\w+\s+)?(?:обуч|повыш|подгот)", re.I)
HEALTH = "Здравоохранение и социальное обеспечение"
MEDICAL = "медицинская_должность"


def client() -> httpx.Client:
    c = httpx.Client(base_url=BASE_URL, headers={"X-Requested-With": "dpo-monitor"}, timeout=600)
    c.post("/api/auth/login", json={"login": os.environ["DPO_LOGIN"], "password": os.environ["DPO_PASSWORD"]}).raise_for_status()
    return c


def window(c: httpx.Client, start: str, end: str) -> dict[str, list[str]]:
    """Номера вакансий периода без повторных публикаций по трём группам."""
    groups: dict[str, list[str]] = {"F_медицинские": [], "F_прочие": [], "N": []}
    with c.stream("GET", "/api/data/tables/core.vacancies/export", params={"fmt": "csv"}) as r:
        r.raise_for_status()
        lines = io.TextIOWrapper(_Raw(r.iter_bytes()), encoding="utf-8-sig", newline="")
        for row in csv.DictReader(lines, delimiter=";"):
            if row["duplicate_of"] or row["territory_code"] in WITHOUT_1PK or not start <= row["creation_date"][:10] <= end:
                continue
            if row["requires_dpo"].lower() not in ("true", "t"):
                groups["N"].append(row["vacancy_id"])
            else:
                groups["F_медицинские" if MEDICAL in row["dpo_markers"] else "F_прочие"].append(row["vacancy_id"])
    return {k: sorted(v) for k, v in groups.items()}


class _Raw(io.RawIOBase):
    """Поток байтов ответа в виде файла."""

    def __init__(self, chunks):
        self.chunks, self.rest = chunks, b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while not self.rest:
            try:
                self.rest = next(self.chunks)
            except StopIteration:
                return 0
        n = min(len(buffer), len(self.rest))
        buffer[:n], self.rest = self.rest[:n], self.rest[n:]
        return n


def texts(c: httpx.Client, ids: list[str]) -> list[dict]:
    """Последняя версия текста каждой вакансии."""
    def one(vacancy_id: str) -> dict:
        r = c.get("/api/data/tables/stg.trudvsem_vacancies",
                  params={"filter_column": "vacancy_id", "filter_value": vacancy_id, "filter_exact": "true", "limit": 50})
        r.raise_for_status()
        return max(r.json()["rows"], key=lambda x: x["date_modify"])
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(one, ids))


def has_words(row: dict) -> bool:
    text = " \n ".join(str(row.get(k) or "") for k in ("requirements", "qualification", "duty"))
    return bool(WORDS.search(text)) or row.get("specialisation") == HEALTH


def main() -> None:
    name, start, end = sys.argv[1:4]
    out = ROOT / name
    if (out / "sample_for_labeling.xlsx").exists():
        raise SystemExit(f"{out} уже есть, готовая разметка не перезаписывается")
    used = {r["vacancy_id"] for f in ROOT.rglob("sample_key.json") for r in json.loads(f.read_text(encoding="utf-8"))["rows"]}
    c, began, rnd = client(), time.time(), random.Random(SEED)
    groups = {k: [i for i in v if i not in used] for k, v in window(c, start, end).items()}
    first = texts(c, rnd.sample(groups["N"], FIRST_PHASE))
    risky = [r for r in first if has_words(r)]
    calm = [r for r in first if not has_words(r)]
    share = len(risky) / len(first)
    total = len(groups["N"])
    population = {"F_медицинские": len(groups["F_медицинские"]), "F_прочие": len(groups["F_прочие"]),
                  "N_слова": round(total * share), "N_без_слов": total - round(total * share)}
    picked = {"N_слова": risky[:SIZES["N_слова"]], "N_без_слов": calm[:SIZES["N_без_слов"]]}
    for k in ("F_медицинские", "F_прочие"):
        picked[k] = texts(c, rnd.sample(groups[k], SIZES[k]))
    rows = [dict(r, stratum=k) for k in SIZES for r in picked[k]]
    rnd.shuffle(rows)
    out.mkdir(parents=True, exist_ok=True)
    write_workbook(rows, out / "sample_for_labeling.xlsx")
    key = {"round": name, "seed": SEED, "window": [start, end], "first_phase": {"texts": len(first), "with_words": len(risky)},
           "strata": {k: {"population": population[k], "sampled": len(picked[k])} for k in SIZES},
           "rows": [{"row": i, "vacancy_id": r["vacancy_id"], "stratum": r["stratum"], "markers": r["dpo_markers"] or [],
                     "training_markers": r["training_markers"] or []} for i, r in enumerate(rows, 1)]}
    (out / "sample_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{name}: строк {len(rows)}, период {start} – {end}, слова об обучении у {share:.1%} вакансий без признака, {time.time() - began:.0f} с")
    for k, s in key["strata"].items():
        print(f"  {k:16s} в совокупности {s['population']:7,}  в выборке {s['sampled']}")


if __name__ == "__main__":
    main()
