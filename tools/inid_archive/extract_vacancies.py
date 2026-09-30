"""Версии вакансий из архива ИНИД «Работа в России» 2018–2021 без текстов и персональных данных.
Архив читается потоком из zip, признаки ДПО ищутся словарём рабочей системы.

python tools/inid_archive/extract_vacancies.py <архив.zip> <выход.tsv.gz> [--limit N]
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import sys
import time
import zipfile
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from dpo_monitor.etl.vacancy_rules import detect_dpo  # noqa: E402

csv.field_size_limit(10**8)
OUT_COLUMNS = ("identifier", "date_creation", "date_posted", "date_last_updated", "date_inactivation", "region",
               "federal_district", "industry", "source_type", "work_places", "dpo_markers")
CHUNK = 20_000


def _date(value: str) -> str:
    value = (value or "").strip()
    return value[:10] if len(value) >= 10 and value[4] == "-" else ""


def convert(rows: list[list[str]], idx: dict[str, int]) -> list[str]:
    out = []
    g = lambda row, name: row[idx[name]] if name in idx and idx[name] < len(row) else ""  # noqa: E731
    for row in rows:
        vacancy = {
            "requirements": " ".join((g(row, "additional_info"), g(row, "requirements_required_certificates"))),
            "duty": g(row, "responsibilities"),
            "qualification": g(row, "requirements_qualifications"),
        }
        region = g(row, "region").strip()
        out.append("\t".join((
            g(row, "identifier").strip(), _date(g(row, "date_creation")), _date(g(row, "date_posted")),
            _date(g(row, "date_last_updated")), _date(g(row, "date_inactivation")),
            region[:2] if len(region) >= 2 and region[:2].isdigit() else "",
            g(row, "federal_district").strip(), g(row, "industry").strip(), g(row, "source").strip(),
            g(row, "work_places").strip(), ",".join(detect_dpo(vacancy)),
        )))
    return out


def _work(args):
    return convert(*args)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive")
    parser.add_argument("output")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    started = time.monotonic()
    total = bad = 0
    with zipfile.ZipFile(args.archive) as z, z.open("vacancies.csv") as raw, \
            gzip.open(args.output + ".part", "wt", encoding="utf-8", compresslevel=5) as out, Pool(args.workers) as pool:
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline=""), delimiter=";")
        header = [h.strip().lower() for h in next(reader)]
        idx = {name: i for i, name in enumerate(header)}
        out.write("\t".join(OUT_COLUMNS) + "\n")

        def chunks():
            nonlocal total, bad
            batch = []
            for row in reader:
                if not row or len(row) < len(header) - 2:
                    bad += 1 if row else 0
                    continue
                batch.append(row)
                total += 1
                if len(batch) == CHUNK:
                    yield batch, idx
                    batch = []
                if args.limit and total >= args.limit:
                    break
            if batch:
                yield batch, idx

        for i, lines in enumerate(pool.imap(_work, chunks(), chunksize=1)):
            out.write("\n".join(lines) + "\n")
            if i % 50 == 0:
                print(f"строк {total:,}, пропущено {bad:,}, {time.monotonic() - started:.0f} с", flush=True)
    Path(args.output + ".part").replace(args.output)
    print(f"Готово: строк {total:,}, пропущено {bad:,}, {time.monotonic() - started:.0f} с", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
