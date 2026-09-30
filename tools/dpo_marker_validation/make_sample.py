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
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from dpo_monitor import paths  # noqa: E402
from dpo_monitor.db.embedded import EmbeddedPostgres  # noqa: E402

ROOT = Path(__file__).resolve().parents[2] / "docs" / "research" / "dpo_marker_validation"
LABELS = ["ДПО", "Профобучение или допуск", "Нет требования", "Неясно"]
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
    wb = Workbook()
    ws = wb.active
    ws.title = "Разметка"
    headers = ["№", "Метка", "Комментарий", "Должность", "Сфера деятельности", "Требования к кандидату",
               "Квалификация", "Обязанности", "Ссылка"]
    widths = [6, 24, 28, 28, 22, 70, 40, 60, 20]
    ws.append(headers)
    for i, r in enumerate(rows, 1):
        ws.append([i, None, None, clean(r["job_name"], 200), r["specialisation"] or "", clean(r["requirements"]),
                   clean(r["qualification"], 600), clean(r["duty"]), r["vacancy_url"] or ""])
    for col, width in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = width
    head_fill = PatternFill("solid", fgColor="DDE6F3")
    label_fill = PatternFill("solid", fgColor="FFF4CC")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = head_fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        row[1].fill = label_fill
    ws.freeze_panes = "D2"
    validation = DataValidation(type="list", formula1='"' + ",".join(LABELS) + '"', allow_blank=True,
                                showErrorMessage=True, errorTitle="Метка", error="Выберите значение из списка")
    ws.add_data_validation(validation)
    validation.add(f"B2:B{len(rows) + 1}")

    guide = wb.create_sheet("Инструкция", 0)
    text = [
        ("Задача", "Для каждой вакансии решите, какое обучение работодатель требует от кандидата. Выбирайте метку в столбце "
                   "«Метка» (жёлтый). Порядок строк случайный, можно остановиться на любой строке."),
        ("ДПО", "Требуется документ о ДПО или прохождение ДПО как условие работы. Это повышение квалификации (в том числе "
                "периодическое – медики, педагоги), профессиональная переподготовка (диплом о переподготовке), сертификат "
                "специалиста или аккредитация медицинского работника. Если переподготовка – один из допустимых вариантов "
                "образования («высшее или профпереподготовка по…»), это тоже ДПО. Медицинские и фармацевтические должности "
                "(врач, медсестра, фельдшер, провизор) – «ДПО», даже если аккредитация в тексте не упомянута, потому что она обязательна по закону."),
        ("Профобучение или допуск", "Требуется документ профессионального обучения или допуск, который не является ДПО. Это "
                                    "удостоверение рабочей профессии (стропальщик, сварщик, тракторист, водитель погрузчика, "
                                    "машинист), группа по электробезопасности, аттестация Ростехнадзора или НАКС, обучение по "
                                    "охране труда, пожарно-технический минимум. «Программы повышения квалификации рабочих» и "
                                    "«переподготовки рабочих» – это профобучение, а не ДПО."),
        ("Нет требования", "Ни ДПО, ни профобучения не требуется. Сюда же – когда обучение ПРЕДЛАГАЕТ работодатель "
                           "(«обучение за счёт компании», «возможность повышения квалификации»), а не требует от кандидата. "
                           "Водительские права, медицинская книжка, справка о несудимости – это не образование, метка «Нет требования»."),
        ("Не учитывается", "Уровень основного образования – среднее общее, среднее профессиональное (СПО), высшее – "
                           "не ДПО и не профобучение. По закону об образовании это отдельный вид (профессиональное "
                           "образование). Решает только то, что требуется сверх него. Опыт работы и навыки тоже не учитываются."),
        ("Желательно", "«Приветствуется», «желательно», «будет преимуществом» – считается требованием (работодатель ищет "
                       "такого кандидата), метка – по виду обучения."),
        ("Неясно", "Текст не позволяет решить (обрезан, противоречив). Кратко поясните в «Комментарии»."),
        ("Если подходят две метки", "Выбирайте «ДПО», если среди требований есть хотя бы одно требование ДПО."),
        ("Важно", "Решайте по тексту вакансии, не угадывая, что нашла система. Её решения в файле намеренно скрыты. "
                  "Файл sample_key.json не открывайте до окончания разметки."),
    ]
    guide.column_dimensions["A"].width = 26
    guide.column_dimensions["B"].width = 120
    guide.append(["Проверка признаков «требуется ДПО» и «требуется профобучение». Инструкция по разметке"])
    guide["A1"].font = Font(bold=True, size=13)
    for title, body in text:
        guide.append([title, body])
    for row in guide.iter_rows(min_row=2):
        row[0].font = Font(bold=True)
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    wb.active = 1
    wb.save(path)


if __name__ == "__main__":
    main()
