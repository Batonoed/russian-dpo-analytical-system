"""Отчёт по территории в Excel. Строится из ответа /api/dashboards/subject, поэтому совпадает с дашбордом."""
from __future__ import annotations

import io
from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from dpo_monitor.forecast import versus
from dpo_monitor.safe_export import neutralize_formulas

HEAD_FILL = PatternFill("solid", fgColor="DDE6F3")
TITLE_FONT = Font(bold=True, size=14)
HEAD_FONT = Font(bold=True)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
FEATURES = {"dpo": "требуется ДПО", "training": "требуется профобучение или допуск"}


def _day(value) -> str:
    if isinstance(value, str):
        value = date.fromisoformat(value[:10])
    return value.strftime("%d.%m.%Y") if value else "–"


def _moment(value) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.strftime("%d.%m.%Y %H:%M") if value else "–"


def _share(value) -> str:
    return "–" if value is None else f"{value * 100:.1f} %".replace(".", ",")


def _int(value) -> str:
    return "–" if value is None else f"{round(value):,}".replace(",", " ")


def _sheet(book: Workbook, title: str, headers: list[str], widths: list[int]):
    sheet = book.create_sheet(title)
    sheet.append(headers)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    for cell in sheet[1]:
        cell.font = HEAD_FONT
        cell.fill = HEAD_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"
    return sheet


def _finish(sheet) -> None:
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=isinstance(cell.value, str))
            cell.border = BORDER


def build(data: dict) -> bytes:
    book = Workbook()
    book.remove(book.active)
    _summary(book, data)
    _weekly(book, data)
    _demand(book, data)
    _premium(book, data)
    _coverage(book, data)
    _rating(book, data)
    buffer = io.BytesIO()
    neutralize_formulas(book)
    book.save(buffer)
    return buffer.getvalue()


def _summary(book: Workbook, data: dict) -> None:
    kpi, forecast, state = data["kpi"], data.get("forecast"), data["state"]
    sheet = book.create_sheet("Отчёт")
    sheet.column_dimensions["A"].width = 58
    sheet.column_dimensions["B"].width = 26
    sheet.column_dimensions["C"].width = 40
    sheet.append([f"Спрос на дополнительное профессиональное образование. {data['territory']['name']}"])
    sheet["A1"].font = TITLE_FONT
    rows = [
        ("", "", ""),
        ("Отчётная неделя", f"{_day(kpi['week_start'])} – {_day(kpi['week_end'])}", ""),
        ("Отчёт сформирован", _moment(datetime.now()), ""),
        ("", "", ""),
        ("Показатель", "Значение", "Пояснение"),
        ("Новых вакансий за неделю", _int(kpi["vacancies_week"]),
         f"неделей раньше {_int(kpi['vacancies_prev_week'])}, изменение {_share(kpi['vacancies_week_change'])}"),
        ("Вакансий с требованием ДПО за неделю", _int(kpi["dpo_week"]),
         f"неделей раньше {_int(kpi['dpo_prev_week'])}, изменение {_share(kpi['dpo_week_change'])}"),
        ("Доля вакансий с требованием ДПО", _share(kpi["dpo_share_week"]),
         f"неделей раньше {_share(kpi['dpo_share_prev_week'])}"),
        ("Вакансий с требованием профобучения или допуска за неделю", _int(kpi["training_week"]),
         f"доля {_share(kpi['training_share_week'])}"),
        ("ДПО-вакансий за 28 дней", _int(kpi["dpo_28d"]),
         (f"место {kpi['dpo_28d_rank']} из {kpi['dpo_28d_peers']}" if kpi.get("dpo_28d_rank") else "")
         + f", изменение к прошлым 28 дням {_share(kpi['dpo_28d_change'])}"),
    ]
    if forecast:
        rows += [
            ("", "", ""),
            ("Прогноз ДПО-вакансий на 7 дней", _int(forecast["next_7"]),
             f"модель {forecast['model_name']}, ошибка недельной суммы {_share(forecast.get('wape_week'))}"),
            ("Прогноз ДПО-вакансий на 28 дней", _int(forecast["next_28"]),
             versus(forecast.get("skill_week"), "базовой модели")),
            ("Расчёт прогноза", _moment(forecast["finished_at"]), f"последний факт {_day(forecast['last_actual_day'])}"),
        ]
    own = [c for c in data["coverage"] if c["log2_ratio"] is not None]
    if own:
        best = max(own, key=lambda c: c["log2_ratio"])
        worst = min(own, key=lambda c: c["log2_ratio"])
        rows += [
            ("", "", ""),
            ("Обеспеченность обучением, лучший раздел ОКВЭД", f"{best['okved_section']}, {best['name']}",
             f"место {best['rank_in_section']} из {best['regions_in_section']}"),
            ("Обеспеченность обучением, слабый раздел ОКВЭД", f"{worst['okved_section']}, {worst['name']}",
             f"место {worst['rank_in_section']} из {worst['regions_in_section']}"),
        ]
    anomalies = data.get("anomalies") or {}
    if anomalies.get("checked_days"):
        items = anomalies["items"]
        last = items[0] if items else None
        rows += [
            ("", "", ""),
            ("Дней вне интервала прогноза за 28 дней", f"{len(items)} из {anomalies['checked_days']}",
             (f"последний {_day(last['day'])}, факт {_int(last['actual'])} при ожидании "
              f"{_int(last['yhat_lower'])} – {_int(last['yhat_upper'])}") if last else "спрос шёл в пределах ожидаемого"),
        ]
    rows += [
        ("", "", ""),
        ("Происхождение данных", "", ""),
        ("Вакансии «Работы России», последний полный день", _day(state["vacancies_last_complete_day"]),
         "дни, наблюдавшиеся неполностью, в отчёт не входят"),
        ("Сведения об обучении, свод 1-ПК за год", state.get("training_year") or "–",
         "годовая форма федерального статистического наблюдения"),
        ("Витрины пересчитаны", _moment(data.get("refreshed_at")), ""),
    ]
    for row in rows:
        sheet.append(list(row))
    for row in sheet.iter_rows(min_row=2):
        row[0].font = HEAD_FONT if row[2].value == "" and row[1].value == "" else Font()
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet["A6"].font = HEAD_FONT
    sheet["B6"].font = HEAD_FONT
    sheet["C6"].font = HEAD_FONT
    for cell in sheet[6]:
        cell.fill = HEAD_FILL


def _weekly(book: Workbook, data: dict) -> None:
    sheet = _sheet(book, "Недельная динамика",
                   ["Неделя", "Новых вакансий", "С требованием ДПО", "Доля ДПО", "Профобучение или допуск"],
                   [26, 16, 18, 12, 22])
    for week in data["weekly"]:
        sheet.append([f"{_day(week['week_start'])} – {_day(week['week_end'])}", week["vacancies"], week["dpo_vacancies"],
                      _share(week["dpo_share"]), week["training_vacancies"]])
    forecast = data.get("forecast")
    if forecast:
        for week in forecast["weeks"]:
            sheet.append([f"{_day(week['week_start'])} – {_day(week['week_end'])} (прогноз)", "",
                          round(week["dpo_vacancies"]), "", ""])
    _finish(sheet)


def _demand(book: Workbook, data: dict) -> None:
    breakdown = data["breakdown"]
    period = f"{_day(breakdown['from'])} – {_day(breakdown['to'])}"
    sheet = _sheet(book, "Спрос на обучение", ["Вид требования", "Признак", "Вакансий", "Доля вакансий периода"],
                   [52, 34, 14, 22])
    totals = breakdown["totals"]
    for requirement in breakdown["requirements"]:
        share = requirement["vacancies"] / totals["vacancies"] if totals["vacancies"] else None
        sheet.append([requirement["name"], FEATURES.get(requirement["feature"], requirement["feature"]),
                      requirement["vacancies"], _share(share)])
    sheet.append([])
    sheet.append([f"Период {period}, всего новых вакансий {_int(totals['vacancies'])}"])
    _finish(sheet)

    professions = _sheet(book, "Профессии", ["Профессия", "Признак", "Вакансий"], [52, 34, 14])
    for feature, part in breakdown["professions"].items():
        for item in part["top"]:
            professions.append([item["profession"], FEATURES.get(feature, feature), item["vacancies"]])
        if part["other"]:
            professions.append([f"Прочие профессии, всего {part['distinct']}", FEATURES.get(feature, feature), part["other"]])
    _finish(professions)


def _premium(book: Workbook, data: dict) -> None:
    sheet = _sheet(book, "Надбавка за ДПО",
                   ["Профессия", "Медиана с требованием ДПО", "Вакансий", "Медиана без требований", "Вакансий",
                    "Разница"], [46, 26, 14, 26, 14, 14])
    for row in data.get("premium") or []:
        sheet.append([row["profession"], round(row["median_dpo"]), row["vacancies_dpo"], round(row["median_base"]),
                      row["vacancies_base"], _share(row["premium"])])
    sheet.append([])
    sheet.append(["Сравниваются медианные зарплаты вакансий одной профессии за год – с требованием ДПО и без требований "
                  "обучения вообще. В каждой группе не менее 10 вакансий. Сравнение описательное и не доказывает, "
                  "что надбавку даёт само обучение."])
    _finish(sheet)


def _significance(row: dict) -> str:
    if row.get("adj_significant") is None:
        return "–"
    return "есть" if row["adj_significant"] else "в пределах погрешности"


def _coverage(book: Workbook, data: dict) -> None:
    sheet = _sheet(book, "Обеспеченность по ОКВЭД",
                   ["Раздел ОКВЭД", "Название", "ДПО-вакансий", "Обучено, человек", "Обучено на одну вакансию",
                    "Типичный субъект раздела", "Обеспеченность, log2", "Место в разделе",
                    "С поправкой на охват, log2", "Стандартная ошибка", "Отличие от типичного", "Место с поправкой",
                    "По вакансиям за год, log2"],
                   [14, 46, 16, 18, 24, 24, 20, 18, 24, 18, 24, 18, 26])
    for row in data["coverage"]:
        sheet.append([row["okved_section"], row["name"], row["dpo_vacancies"],
                      None if row["trained"] is None else round(row["trained"]),
                      None if row["trained_per_vacancy"] is None else round(row["trained_per_vacancy"], 2),
                      None if row["base_per_vacancy"] is None else round(row["base_per_vacancy"], 2),
                      None if row["log2_ratio"] is None else round(row["log2_ratio"], 2),
                      f"{row['rank_in_section']} из {row['regions_in_section']}" if row["rank_in_section"] else "–",
                      None if row.get("adj_log2") is None else round(row["adj_log2"], 2),
                      None if row.get("adj_error") is None else round(row["adj_error"], 2),
                      _significance(row), f"{row['adj_rank']} из {row['adj_regions']}" if row.get("adj_rank") else "–",
                      None if row.get("adj_check") is None else round(row["adj_check"], 2)])
    sheet.append([])
    if data["coverage"]:
        sheet.append(["Обеспеченность – двоичный логарифм отношения обученных на одну ДПО-вакансию к типичному субъекту "
                      "того же раздела. Ноль – как у типичного субъекта, плюс один – вдвое больше, минус один – вдвое меньше. "
                      "Первое место в разделе у субъекта с самой высокой обеспеченностью."])
        sheet.append(["Поправка учитывает, что портал «Работа России» по-разному охватывает субъекты. Спрос оценён по вакантным "
                      "местам Росстата и доле вакансий портала с требованием ДПО. Обучение и вакантные места взяты в среднем "
                      "за одни и те же три года."])
        sheet.append(["Стандартная ошибка учитывает колебания обучения и вакантных мест по годам и различия между работодателями. "
                      "«В пределах погрешности» означает, что 95 %-й интервал включает типичный субъект. Последний столбец – "
                      "проверка с долей вакансий с требованием ДПО за год."])
        sheet.append(["Обучение учтено там, где находится учебная организация, а не там, где работает слушатель. Низкая "
                      "обеспеченность говорит о малом объёме местного обучения. Нехватку обученных работников она "
                      "не доказывает, они могли учиться в другом регионе."])
    else:
        sheet.append(["Обеспеченность считается для субъектов и федеральных округов относительно типичного субъекта "
                      "раздела ОКВЭД. Для России в целом сравнивать не с чем, поэтому показатель не определён."])
    _finish(sheet)


def _rating(book: Workbook, data: dict) -> None:
    section = next((s for s in data["sections"] if s["okved_row_no"] == data["section"]), None)
    title = f"раздел {section['okved_section']}" if section else "выбранный раздел"
    sheet = _sheet(book, "Рейтинг территорий",
                   ["Территория", "Вид", "ДПО-вакансий за 28 дней", "Место по числу", "Изменение", "Доля ДПО в вакансиях", "Место по доле",
                    f"Обеспеченность, {title}", "Место по обеспеченности",
                    "С поправкой на охват", "Место с поправкой", "Отличие от типичного"], [42, 18, 24, 16, 16, 22, 16, 30, 24, 24, 18, 24])
    for kind, rows in (("субъект", data["regions"]), ("федеральный округ", data["districts"])):
        for row in sorted(rows, key=lambda r: r["dpo_28d"], reverse=True):
            change = (row["dpo_28d"] - row["dpo_prev_28d"]) / row["dpo_prev_28d"] if row.get("dpo_prev_28d") else None
            sheet.append([row["name"], kind, row["dpo_28d"], row.get("dpo_28d_rank"), _share(change), _share(row.get("dpo_share")),
                          row.get("dpo_share_rank"), None if row.get("coverage_log2") is None else round(row["coverage_log2"], 2),
                          row.get("rank_in_section"), None if row.get("adj_log2") is None else round(row["adj_log2"], 2),
                          row.get("adj_rank"), _significance(row)])
    sheet.append([])
    sheet.append(["Первое место у самого высокого значения. Субъекты и округа считаются отдельно, территории без вакансий в счёт не идут."])
    _finish(sheet)
