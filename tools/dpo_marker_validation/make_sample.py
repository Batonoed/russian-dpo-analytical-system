"""Стратифицированная выборка вакансий для проверки признаков ручной разметкой.
Слои – по главному маркеру признака, пограничные и случайные вакансии без признаков.
Вакансии прошлых раундов не повторяются. Разметка слепая, ключ слоёв хранится отдельно.

python tools/dpo_marker_validation/make_sample.py round2 (с DPO_HOME dev-экземпляра)
"""
from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path

import psycopg
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.worksheet.datavalidation import DataValidation
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import guide  # noqa: E402
from dpo_monitor import paths  # noqa: E402
from dpo_monitor.db.embedded import EmbeddedPostgres  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "docs" / "research" / "dpo_marker_validation"
# Слова, близкие к теме. Вакансия с ними без признака – вероятный пропуск
NEAR_RE = r"(обучени|курс|сертифик|удостовер|аттестац|допуск|квалификац|свидетельств|аккредит|корочк|переобуч|лицензи|стажировк)"

# Слои и объёмы раундов
ROUNDS = {
    "round1": {"seed": 20260918, "out": ROOT, "flag": "dpo",
               "strata": [("F", "dpo_markers", ["дпо", "повышение_квалификации", "переподготовка", "сертификат_специалиста",
                                                 "аттестация", "группа_допуска", "удостоверение"], 30)],
               "near": 110, "rand": 80},
    "round2": {"seed": 20260919, "out": ROOT / "round2", "flag": "both",
               "strata": [("D", "dpo_markers", ["дпо", "повышение_квалификации", "переподготовка", "сертификат_специалиста",
                                                 "медицинская_должность"], 16),
                          ("T", "training_markers", ["удостоверение", "группа_допуска", "аттестация", "профобучение"], 14)],
               "near": 60, "rand": 44},
}

PHONE = re.compile(r"(\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def clean(text: str | None, limit: int = 1500) -> str:
    """Контакты маскируются, длинный текст обрезается."""
    if not text:
        return ""
    text = EMAIL.sub("[e-mail]", PHONE.sub("[телефон]", text))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit] + " …"


BASE = """
    select v.vacancy_id, v.job_name, v.specialisation, v.territory_code, v.source_type, v.dpo_markers, v.training_markers,
           v.vacancy_url, s.requirements, s.duty, s.qualification
      from core.vacancies v
      join stg.trudvsem_vacancies s on s.vacancy_id = v.vacancy_id and s.date_modify = v.date_modify
     where v.duplicate_of is null and coalesce(s.requirements, s.duty, s.qualification) is not null
       and not (v.vacancy_id = any(%(exclude)s))
"""
NEAR_COND = f"concat_ws(' ', s.requirements, s.duty, s.qualification) ~* '{NEAR_RE}'"


def previous_ids(name: str) -> list[str]:
    ids = []
    for other, cfg in ROUNDS.items():
        if other == name:
            break
        key = cfg["out"] / "sample_key.json"
        if key.exists():
            ids += [r["vacancy_id"] for r in json.loads(key.read_text(encoding="utf-8"))["rows"]]
    return ids


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "round2"
    cfg = ROUNDS[name]
    assert str(paths.runtime_root()).endswith("DPOMonitorDev"), "выборка строится только из dev-экземпляра"
    exclude = previous_ids(name)
    pg = EmbeddedPostgres(55440)
    started_here = not pg.is_running()  # запущенное приложение не останавливается
    pg.start()
    rng = random.Random(cfg["seed"])
    rows, strata = [], {}
    no_flag = "not v.requires_dpo" if cfg["flag"] == "dpo" else "not v.requires_dpo and not v.requires_training"
    try:
        with psycopg.connect(pg.dsn("dpo_monitor", superuser=True), row_factory=dict_row) as conn:
            conn.execute("select setseed(%s)", (cfg["seed"] % 10 ** 8 / 10 ** 8,))
            for prefix, column, order, per in cfg["strata"]:
                primary = "(select m from unnest(array[%s]) with ordinality u(m, i) where m = any(v.%s) order by i limit 1)" % (
                    ", ".join(f"'{m}'" for m in order), column)
                base_flag = "v.requires_dpo" if prefix in ("F", "D") else "v.requires_training and not v.requires_dpo"
                for marker in order:
                    where = f"{base_flag} and {primary} = '{marker}'"
                    size = conn.execute(f"select count(*) as n from ({BASE} and {where}) x", {"exclude": exclude}).fetchone()["n"]
                    part = conn.execute(f"{BASE} and {where} order by random() limit {per}", {"exclude": exclude}).fetchall()
                    strata[f"{prefix}_{marker}"] = {"population": size, "sampled": len(part)}
                    rows += [dict(r, stratum=f"{prefix}_{marker}") for r in part]
            for stratum, cond, limit in (("N_near", NEAR_COND, cfg["near"]), ("N_rand", f"not ({NEAR_COND})", cfg["rand"])):
                where = f"{no_flag} and {cond}"
                size = conn.execute(f"select count(*) as n from ({BASE} and {where}) x", {"exclude": exclude}).fetchone()["n"]
                part = conn.execute(f"{BASE} and {where} order by random() limit {limit}", {"exclude": exclude}).fetchall()
                strata[stratum] = {"population": size, "sampled": len(part)}
                rows += [dict(r, stratum=stratum) for r in part]
    finally:
        if started_here:
            pg.stop()

    rng.shuffle(rows)
    out = cfg["out"]
    out.mkdir(parents=True, exist_ok=True)
    write_workbook(rows, out / "sample_for_labeling.xlsx")
    key = [{"row": i + 1, "vacancy_id": r["vacancy_id"], "stratum": r["stratum"], "markers": r["dpo_markers"] or [],
            "training_markers": r["training_markers"] or []} for i, r in enumerate(rows)]
    (out / "sample_key.json").write_text(json.dumps({"round": name, "seed": cfg["seed"], "strata": strata, "rows": key},
                                                    ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(s["population"] for s in strata.values())
    print(f"{name}: строк {len(rows)}; совокупность {total:,}; исключено вакансий прошлых раундов {len(exclude)}")
    for stratum, s in strata.items():
        print(f"  {stratum:32s} в совокупности {s['population']:7,}  в выборке {s['sampled']}")


def write_workbook(rows: list[dict], path: Path) -> None:
    """Лист «Разметка» с жёлтыми столбцами для заполнения, листы с инструкцией и примерами."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Разметка"
    columns = [("№", 5), ("Метка", 21), ("Обязательность", 17), ("Комментарий", 22), ("Должность", 28),
               ("Требования к кандидату", 78), ("Квалификация", 32), ("Обязанности", 60), ("Сфера деятельности", 22), ("Ссылка", 12)]
    ws.append([name for name, _ in columns])
    for i, r in enumerate(rows, 1):
        ws.append([i, None, None, None, clean(r["job_name"], 300), clean(r["requirements"], 6000), clean(r["qualification"], 2000),
                   clean(r["duty"], 6000), r["specialisation"] or "", None])
        if r["vacancy_url"]:
            ws.cell(i + 1, 10).value = "открыть"
            ws.cell(i + 1, 10).hyperlink = r["vacancy_url"]
            ws.cell(i + 1, 10).font = Font(color="1F5FBF", underline="single")
    for col, (_, width) in enumerate(columns, 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = width
    for cell in ws[1]:
        cell.font, cell.fill = guide.BOLD, guide.HEAD
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment, cell.border = guide.WRAP, guide.LINE
        for cell in row[1:4]:
            cell.fill = guide.YELLOW
        lines = max(1 + len(str(cell.value or "")) // max(1, round(width * 1.05)) for cell, (_, width) in zip(row, columns))
        ws.row_dimensions[row[0].row].height = min(330, 15.5 * lines + 4)
    ws.freeze_panes = "F2"
    ws.auto_filter.ref = f"A1:J{len(rows) + 1}"
    for letter, values in (("B", guide.LABELS), ("C", guide.STRICTNESS)):
        check = DataValidation(type="list", formula1='"' + ",".join(values) + '"', allow_blank=True, showErrorMessage=True,
                               errorTitle="Разметка", error="Выберите значение из списка")
        ws.add_data_validation(check)
        check.add(f"{letter}2:{letter}{len(rows) + 1}")
    guide.add_sheets(wb, f'=COUNTA(Разметка!B2:B{len(rows) + 1})&" из {len(rows)}"')
    wb.active = 0
    wb.save(path)


if __name__ == "__main__":
    main()
