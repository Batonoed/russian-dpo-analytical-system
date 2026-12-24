"""Загрузчик вакантных мест ЕМИСС, показатель 57768."""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.etl.http import SourceUnavailable  # noqa: E402
from dpo_monitor.etl.sources.rosstat_vacant import (  # noqa: E402
    load_years, parse_filters, parse_grid, request_form, resolve_territory, section_rows)

TITLES = ["СЕЛЬСКОЕ ХОЗЯЙСТВО", *[f"РАЗДЕЛ {i}" for i in range(1, 5)], "СТРОИТЕЛЬСТВО", *[f"РАЗДЕЛ {i}" for i in range(6, 15)],
          "ОБРАЗОВАНИЕ", "ДЕЯТЕЛЬНОСТЬ В ОБЛАСТИ ЗДРАВООХРАНЕНИЯ", "РАЗДЕЛ 17", "РАЗДЕЛ 18", "РАЗДЕЛ 19",
          "ДЕЯТЕЛЬНОСТЬ ЭКСТЕРРИТОРИАЛЬНЫХ ОРГАНИЗАЦИЙ"]


def page(titles=TITLES) -> str:
    okved = ",".join(f"{100 + i}: {{ title: '{t}', order: {i} }}" for i, t in enumerate(["Всего по видам", *titles]))
    return ("new FGrid({ title: 'x', filters: { 0: { title: 'Показатель', values: { 57768: { title: 'Работники: \\'всего\\' {a}' } } },"
            " 3: { title: 'Год', values: { 2025: { title: '2025' }, 2026: { title: '2026' }, } },"
            " 30611: { title: 'Единица', values: { 9: { title: 'человек' } } },"
            " 33560: { title: 'Период', values: { 41: { title: 'I квартал' }, 44: { title: 'IV квартал' } } },"
            " 57831: { title: 'ОКАТО', values: { 7: { title: 'Псковская область' } } },"
            f" 57940: {{ title: 'ОКВЭД', values: {{ {okved} }} }} }}, left_columns: [57940] }});")


def test_filters_and_sections():
    filters = parse_filters(page())
    assert filters["0"]["values"]["57768"]["title"] == "Работники: 'всего' {a}"
    sections = section_rows(filters)
    assert len(sections) == 21 and sections["101"] == (2, "СЕЛЬСКОЕ ХОЗЯЙСТВО")
    assert sections["117"] == (18, "ДЕЯТЕЛЬНОСТЬ В ОБЛАСТИ ЗДРАВООХРАНЕНИЯ")
    form = request_form(filters, [2026], sections)
    assert ("selectedFilterIds", "3_2026") in form and ("selectedFilterIds", "3_2025") not in form
    assert ("selectedFilterIds", "57940_100") not in form  # итог по всем видам не запрашивается


def test_default_years_cover_training():
    # Три года сводов 1-ПК до текущего года и сам текущий
    assert load_years(list(range(2017, 2027)), None) == [2023, 2024, 2025, 2026]
    assert load_years([2025, 2026], []) == [2025, 2026]
    assert load_years([2025, 2026], ["2025"]) == [2025]
    with pytest.raises(SourceUnavailable) as exc:
        load_years([2025, 2026], [2016])
    assert exc.value.kind == "params"


@pytest.mark.parametrize("text", ["<html>технические работы</html>", page(TITLES[:-1]), page(TITLES[::-1])])
def test_changed_page_is_rejected(text):
    with pytest.raises(SourceUnavailable) as exc:
        section_rows(parse_filters(text))
    assert exc.value.kind == "format"


def test_grid_values():
    filters = parse_filters(page())
    payload = {"results": [
        {"dim57831": "Псковская область", "dim57940": "ОБРАЗОВАНИЕ", "dim2025_44": "1 234,5", "dim2026_41": ""},
        {"dim57831": "Псковская область", "dim57940": "Всего по видам", "dim2025_44": "9"}]}
    assert parse_grid(payload, filters, section_rows(filters)) == [("Псковская область", 17, date(2025, 10, 1), 1234.5)]


class Territories:
    known = {"Архангельская область (кроме Ненецкого автономного округа)": "29", "Республика Саха (Якутия)": "14",
             "Республика Адыгея": "01", "Город Москва": "77", "Кемеровская область": "42", "Архангельская область": "29",
             "Краснодарский край": "23", "Сибирский федеральный округ": "FD-SIB"}

    def resolve_name(self, name):
        return self.known.get(name)


@pytest.mark.parametrize("name, code", [
    ("Республика Саха (Якутия)", "14"), ("Республика Адыгея (Адыгея)", "01"), ("Кемеровская область - Кузбасс", "42"),
    ("Город Москва столица Российской Федерации город федерального значения", "77"),
    ("Архангельская область (кроме Ненецкого автономного округа)", "29"), ("Архангельская область", None),
    ("Краснодарский край (с учетом ФТ «Сириус»)", None), ("Краснодарский край", "23"),
    ("Сибирский федеральный округ (до 03.11.2018)", None), ("Российская Федерация без учета новых субъектов", None),
])
def test_territories(name, code):
    assert resolve_territory(name, Territories()) == code
