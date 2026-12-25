"""Приложение к статье: значения показателя по всем субъектам. Запуск после calc.py: python supplement.py."""
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

H = Path(__file__).parent; OUT = H / "Значения по субъектам.xlsx"
rd = lambda p: pd.read_csv(p, sep=";", encoding="utf-8-sig", dtype={"r": str})
reg = rd(H / "данные" / "субъекты.csv").set_index("r"); Q, P = rd(H / "result_Q.csv").set_index("r"), rd(H / "result_P.csv").set_index("r")
FD = {"FD-CEN": "Центральный", "FD-NW": "Северо-Западный", "FD-S": "Южный", "FD-NC": "Северо-Кавказский", "FD-VOL": "Приволжский", "FD-URAL": "Уральский", "FD-SIB": "Сибирский", "FD-FE": "Дальневосточный"}
wb = Workbook(); thin = Side(style="thin", color="D0D4D9"); yes = lambda v: "да" if v else "нет"


def sheet(ws, title, cols, data):
    """cols: заголовок, ширина, формат числа, значение по коду и строке расчёта."""
    ws.title = title; ws.append([c[0] for c in cols])
    for r, x in data.iterrows(): ws.append([None if pd.isna(v := c[3](r, x)) else v for c in cols])
    for c in ws[1]: c.font = Font(bold=True); c.fill = PatternFill("solid", fgColor="E8EEF5"); c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row):
        for c, col in zip(row, cols):
            c.border = Border(bottom=thin)
            if c.row > 1 and col[2]: c.number_format = col[2]
    for i, c in enumerate(cols, 1): ws.column_dimensions[get_column_letter(i)].width = c[1]
    ws.row_dimensions[1].height = 94; ws.freeze_panes = "D2"; ws.auto_filter.ref = ws.dimensions


get = lambda k: (lambda r, x: x[k])
head = [("Код", 6, None, lambda r, x: r), ("Субъект", 38, None, get("name")), ("Сокращение на Рисунке 1", 13, None, lambda r, x: reg.abbr[r])]
main = [("Обеспеченность y*", 16, "0.00", get("y")), ("Стандартная ошибка", 13, "0.00", get("se")), ("Число степеней свободы", 13, "0.0", get("df")), ("p", 9, "0.000", get("p")), ("Отличие значимо, p < 0,05", 13, None, lambda r, x: yes(x.p < 0.05)), ("Значимо с поправкой Бенджамини-Хохберга", 18, None, lambda r, x: yes(x.bh))]
emp = [(f"По отчётам работодателей на 100 работников, {y}" if y == 2010 else f"То же, {y}", 19 if y == 2010 else 9, "0.0", get(f"emp_{y}")) for y in (2010, 2013, 2016, 2020)]
sheet(wb.active, "Здравоохранение", head + [("Федеральный округ", 19, None, lambda r, x: FD[x.fd])] + main + [("Обучено в год, 2023-2025", 13, "0", get("T")), ("Вакантных мест, 2023-2025", 13, "0", get("V")), ("Вакансий портала", 11, "0", get("P")), ("Из них с требованием ДПО", 13, "0", get("D")), ("Доля вакансий с требованием ДПО", 13, "0.00", get("d")),
      ("Обучено местными организациями на 100 работников, 2023-2025", 20, "0.0", get("t100")), ("То же, 2020", 9, "0.0", get("pk100"))] + emp + [("Вакантных мест на 100 работников", 14, "0.0", get("vac100")), ("Обучено на одного работника относительно типичного субъекта, двоичный логарифм", 22, "0.00", get("y_e")), ("p по численности работников", 13, "0.000", get("p_e")),
      ("Значимо по численности с поправкой Бенджамини-Хохберга", 20, None, lambda r, x: yes(x.bh_e)), ("Вуз или институт Минздрава", 13, None, lambda r, x: yes(x.vuz))], Q.sort_values("y"))
wb.active.conditional_formatting.add(f"E2:E{len(Q) + 1}", ColorScaleRule(start_type="num", start_value=-3, start_color="E0936B", mid_type="num", mid_value=0, mid_color="FFFFFF", end_type="num", end_value=3, end_color="86B1D6"))
sheet(wb.create_sheet(), "Образование", head + main, P.sort_values("y"))
Y = rd(H / "typology.csv").set_index("r"); GO = ["редко", "мало", "много", "обычно"]
sheet(wb.create_sheet(), "Типология", head[:2] + [("Федеральный округ", 19, None, lambda r, x: FD[x.fd])] + [("Группа", 11, None, get("group")), ("Обучено местными организациями на 100 работников, 2023-2025", 20, "0.0", get("t100")), ("То же, отношение к медиане", 13, "0.00", get("local")), ("Частота обучения работников, среднее по обследованиям отношение к медиане", 22, "0.00", get("job")), ("Обследований ниже медианы", 14, "0", get("below")), ("Обследований с данными", 14, "0", get("surveys"))] + emp + [("Обеспеченность y*", 16, "0.00", get("y")), ("Вуз или институт Минздрава", 13, None, lambda r, x: yes(x.vuz)), ("Число обученных за 2023-2025 годы менялось больше чем вчетверо", 18, None, lambda r, x: yes(x.shaky)), ("Малый объём подтверждают обе базы", 14, None, lambda r, x: yes(x.firm))], Y.assign(o=Y.group.map(GO.index)).sort_values(["o", "local"]))
ws = wb.create_sheet("Пояснения"); full = lambda codes: ", ".join(f"{reg.name[r]} ({reg.abbr[r]})" for r in codes); miss, new = ("06", "09", "79", "83", "87"), ("90", "93", "94", "95")
assert set(miss) | set(new) | set(Q.index) == set(reg.dropna(subset=["abbr"]).index)
for a, b in (("Обеспеченность y*", "Двоичный логарифм числа обученных на единицу спроса относительно медианы субъектов. −1 означает вдвое меньше типичного субъекта, 1 вдвое больше"),
             ("Что показывает", "Предложение обучения, которое создают организации самого субъекта. Низкое значение не означает, что работники обучены хуже"),
             ("Обучение", "Форма № 1-ПК, разделы 2.3.1 и 2.3.2, графа 4, раздел Q или P, среднее за 2023-2025 годы. Слушатель учитывается по месту обучающей организации. Малые предприятия форму не сдают"),
             ("Спрос", "Вакантные места (ЕМИСС 57768), среднее по концам кварталов 2023-2025 годов, умноженные на долю вакансий портала «Работа России» с требованием ДПО за 19.09-18.12.2026"),
             ("Отчёты работодателей", "Форма № 1-кадры за 2010, 2013, 2016 и 2020 годы (ЕМИСС 40573, 57977, 61491), работник учитывается по месту работы. Малых предприятий в отчётах нет. Состав видов обучения менялся, уровни разных лет напрямую не сравниваются"),
             ("Не рассчитано", "Меньше 30 вакансий здравоохранения с требованием ДПО: " + full(miss) + ". Своды формы № 1-ПК не опубликованы: " + full(new)),
             ("Численность работников", "ЕМИСС 58699, среднее за 2023-2025 годы. Отличие от типичного субъекта проверено так же, как для y*, ошибка учитывает колебания обучения и численности за три года"),
             ("Типология", "85 субъектов, вакансии не используются. Редко: частота обучения работников не выше 75% медианы, это главный признак. Мало: местное обучение вдвое и более ниже медианы, много: вдвое и более выше"),
             ("Образование", "Рейтинг зависит от выбора базы (вакансии или численность работников), поэтому в статье не обсуждается")):
    ws.append([a, b])
ws.column_dimensions["A"].width = 24; ws.column_dimensions["B"].width = 110
for row in ws.iter_rows():
    row[0].font = Font(bold=True)
    for c in row: c.alignment = Alignment(wrap_text=True, vertical="top")
wb.save(OUT); print(OUT.name, len(Q), len(P))
