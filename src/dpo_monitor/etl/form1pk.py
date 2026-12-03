"""Парсер книги свода 1-ПК.

Таблицы стоят на листах в разных местах, поэтому разбор опирается на строку нумерации граф
(графа 1 – наименование, 2 – номер строки, 3 и далее – значения). Шапка над ней даёт подписи граф.

Ячейки «Х» в книгах защищены от ввода, поля ввода сняты с защиты. Показателя в «Х» нет, число
в ней отклоняется. Пустое поле ввода означает ноль и в длинном формате не хранится.

Своды 2014–2015 годов устроены как лист на раздел, как и с 2018 года (2015 – в формате xls). Своды 2016–2017
годов сохранены печатной формой, по несколько разделов на листе «стр.N_M». Строка показателя там занимает
несколько строк листа, их границы задаёт объединённая ячейка номера строки.
"""
from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

import openpyxl

SECTION_SHEET = re.compile(r"^Раздел\s+(\d+(?:\.\d+)*)\s*$")
PRINT_SHEET = re.compile(r"^стр\.\s*\d", re.IGNORECASE)
PRINT_HEADING = re.compile(r"^\s*(\d+(?:\.\d+)+)\.\s+\S")
TITLE_SHEETS = ("Титульный лист", "стр.1")
EMPTY_MARKS = {"", "-", "–", "—", "х", "Х", "x", "X"}


@dataclass
class Row:
    no: int
    name: str
    indent: int


@dataclass
class Section:
    code: str
    title: str
    units: str | None
    rows: dict[int, Row] = field(default_factory=dict)
    columns: dict[int, str] = field(default_factory=dict)
    cells: list[tuple[int, int, Decimal]] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    locked: set[tuple[int, int]] = field(default_factory=set)  # ячейки «Х», строка и графа


@dataclass
class Workbook:
    territory_name: str | None
    year: int | None
    approved_by: str | None
    sections: dict[str, Section]
    warnings: list[str] = field(default_factory=list)

    def structure_signature(self) -> str:
        """Хеш структуры бланка (разделы, строки, подписи граф)."""
        parts = []
        for code in sorted(self.sections, key=section_sort_key):
            s = self.sections[code]
            parts.append(f"S|{code}|{normalize_text(s.title)}")
            parts += [f"R|{code}|{r.no}|{normalize_text(r.name)}" for r in sorted(s.rows.values(), key=lambda r: r.no)]
            parts += [f"C|{code}|{no}|{normalize_text(c)}" for no, c in sorted(s.columns.items())]
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def section_sort_key(code: str) -> tuple[int, ...]:
    return tuple(int(p) for p in code.split("."))


def normalize_text(value: str) -> str:
    text = str(value).replace(" ", " ").replace("ё", "е").replace("Ё", "Е")
    text = re.sub(r"-\s*\n\s*", "", text)  # перенос слова
    return re.sub(r"\s+", " ", text).strip()


def is_locked(cell) -> bool:
    """Ячейка «Х» – защищённая от ввода."""
    protection = getattr(cell, "protection", None)
    return bool(protection is not None and protection.locked)


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and float(value).is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def parse_value(value) -> tuple[Decimal | None, str | None]:
    """Число, пусто или нечисловой текст."""
    if value is None or isinstance(value, bool):
        return None, None
    if isinstance(value, (int, float)):
        return Decimal(str(value)), None
    text = str(value).strip()
    if text in EMPTY_MARKS:
        return None, None
    try:
        return Decimal(text.replace(" ", "").replace(" ", "").replace(",", ".")), None
    except InvalidOperation:
        return None, text


class _Sheet:
    """Значения листа, в том числе размноженные по объединённым ячейкам."""

    def __init__(self, ws) -> None:
        self.raw: dict[tuple[int, int], object] = {}
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None and not (isinstance(cell.value, str) and not cell.value.strip()):
                    self.raw[(cell.row, cell.column)] = cell.value
        self.filled = dict(self.raw)
        for merged in ws.merged_cells.ranges:
            top_left = self.raw.get((merged.min_row, merged.min_col))
            if top_left is None:
                continue
            for r in range(merged.min_row, merged.max_row + 1):
                for c in range(merged.min_col, merged.max_col + 1):
                    self.filled.setdefault((r, c), top_left)
        self.max_row = max((r for r, _ in self.filled), default=0)

    def row_cells(self, row: int, source: dict) -> list[tuple[int, object]]:
        return sorted((c, v) for (r, c), v in source.items() if r == row)


def _find_numbering(sheet: _Sheet) -> tuple[int, dict[int, int]] | None:
    """Строка нумерации граф и столбец каждой графы."""
    best = None
    for row in range(1, sheet.max_row + 1):
        cells = sheet.row_cells(row, sheet.raw)
        mapping, expected = {}, 1
        for column, value in cells:
            number = _as_int(value)
            if number == expected:
                mapping[number] = column
                expected += 1
            elif mapping:
                break
        if len(mapping) >= 3 and (best is None or len(mapping) > len(best[1])):
            best = (row, mapping)
    return best


def parse_section(ws, code: str) -> Section | None:
    sheet = _Sheet(ws)
    found = _find_numbering(sheet)
    if not found:
        return None
    num_row, graphs = found
    name_col, rowno_col = graphs[1], graphs[2]

    # Шапка начинается с верхней строки ячейки «Наименование показателя», она бывает объединена
    header_start = num_row - 1
    found_header = False
    for row in range(num_row - 1, 0, -1):
        value = sheet.filled.get((row, name_col))
        if isinstance(value, str) and value.strip().lower().startswith("наименовани"):
            header_start, found_header = row, True
        elif found_header:
            break

    title_lines, units = [], None
    for row in range(1, header_start):
        texts = [normalize_text(v) for _, v in sheet.row_cells(row, sheet.raw) if isinstance(v, str)]
        for text in texts:
            if text.lower().startswith("код по океи") or text.lower().startswith("коды по океи"):
                units = text
            elif text:
                title_lines.append(text)
    section = Section(code=code, title=" / ".join(dict.fromkeys(title_lines)), units=units)

    for number, column in graphs.items():
        if number < 3:
            continue
        parts = []
        for row in range(header_start, num_row):
            value = sheet.filled.get((row, column))
            if isinstance(value, str) and normalize_text(value) and (not parts or parts[-1] != normalize_text(value)):
                parts.append(normalize_text(value))
        section.columns[number] = " / ".join(parts)

    data: list[tuple[int, int, bool, object]] = []
    for row in range(num_row + 1, sheet.max_row + 1):
        row_no = _as_int(sheet.raw.get((row, rowno_col)))
        if row_no is None:
            continue
        name_parts, first_raw = [], None
        for column in range(name_col, rowno_col):
            value = sheet.filled.get((row, column))
            if isinstance(value, str) and normalize_text(value):
                if first_raw is None:
                    first_raw = value
                if normalize_text(value) not in name_parts:
                    name_parts.append(normalize_text(value))
        indent = len(first_raw) - len(first_raw.lstrip(" ")) if first_raw else 0
        section.rows[row_no] = Row(no=row_no, name=" / ".join(name_parts), indent=indent)
        for number, column in graphs.items():
            if number >= 3:
                data.append((row_no, number, is_locked(ws.cell(row=row, column=column)), sheet.raw.get((row, column))))

    _apply_cells(section, data)
    return section


def _title_info(wb) -> tuple[str | None, int | None, str | None]:
    title = next((name for name in TITLE_SHEETS if name in wb.sheetnames), None)
    if title is None:
        return None, None, None
    sheet = _Sheet(wb[title])
    territory = year = approved = None
    for (row, column), value in sorted(sheet.raw.items()):
        if not isinstance(value, str):
            continue
        text = normalize_text(value)
        if text.startswith("Наименование отчитывающейся организации") and territory is None:
            following = [v for c, v in sheet.row_cells(row, sheet.raw) if c > column and isinstance(v, str)]
            territory = normalize_text(following[0]) if following else None
        elif text == "за" and year is None:
            following = [_as_int(v) for c, v in sheet.row_cells(row, sheet.raw) if c > column]
            year = next((v for v in following if v), None)
        elif text.startswith("Приказ Росстата") and approved is None:
            approved = text
    return territory, year, approved


def parse_workbook(content: bytes, file_name: str = "") -> Workbook:
    if file_name.lower().endswith(".xls"):
        wb = _xls_to_openpyxl(content)
    else:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    territory, year, approved = _title_info(wb)
    result = Workbook(territory_name=territory, year=year, approved_by=approved, sections={})
    names = [n.strip() for n in wb.sheetnames]
    if not any(SECTION_SHEET.match(n) for n in names) and any(PRINT_SHEET.match(n) for n in names):
        result.sections = parse_print_workbook(wb, result.warnings)
        return result
    for name in wb.sheetnames:
        match = SECTION_SHEET.match(name.strip())
        if not match:
            continue
        section = parse_section(wb[name], match.group(1))
        if section is None:
            result.warnings.append(f"Лист «{name}» – не найдена строка нумерации граф")
        else:
            result.sections[section.code] = section
    return result


def _apply_cells(section: Section, data: list[tuple[int, int, bool, object]]) -> None:
    """Значения раздела с правилом ячеек «Х». data – строка, графа, защищена ли ячейка, исходное значение."""
    code = section.code
    # Если защищено всё, разметки полей ввода нет и «Х» не определяются
    has_markup = any(not locked for _, _, locked, _ in data)
    for row_no, number, locked, raw in data:
        locked = locked and has_markup
        if locked:
            section.locked.add((row_no, number))
        value, bad = parse_value(raw)
        if bad is not None:
            section.rejected.append(f"раздел {code}, строка {row_no}, графа {number} – «{bad[:60]}»")
        elif value is not None:
            if locked:
                section.rejected.append(f"раздел {code}, строка {row_no}, графа {number} – значение {value} в ячейке «Х», "
                                        "закрытой бланком для заполнения")
            elif value < 0:
                section.rejected.append(f"раздел {code}, строка {row_no}, графа {number} – отрицательное значение {value}")
            else:
                section.cells.append((row_no, number, value))


def _xls_to_openpyxl(content: bytes) -> openpyxl.Workbook:
    """Книга xls в виде книги openpyxl с теми же значениями, объединениями и защитой ячеек."""
    import xlrd
    from openpyxl.styles import Protection

    book = xlrd.open_workbook(file_contents=content, formatting_info=True)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for sheet in book.sheets():
        ws = wb.create_sheet(sheet.name[:31])
        for r in range(sheet.nrows):
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_NUMBER and float(value).is_integer():
                    value = int(value)
                elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                    value = None
                target = ws.cell(row=r + 1, column=c + 1, value=value)
                target.protection = Protection(locked=bool(book.xf_list[sheet.cell_xf_index(r, c)].protection.cell_locked))
        for rlo, rhi, clo, chi in sheet.merged_cells:
            if rhi - rlo > 1 or chi - clo > 1:
                ws.merge_cells(start_row=rlo + 1, end_row=rhi, start_column=clo + 1, end_column=chi)
    return wb


def _numbering(sheet: _Sheet, row: int) -> dict[int, int] | None:
    """Нумерация граф в строке листа или None. Графы 1, 2 и далее подряд с 3-й или, у продолжения таблицы, с любой."""
    cells = sheet.row_cells(row, sheet.raw)
    if not cells or _as_int(cells[0][1]) != 1:  # у строки данных первой идёт наименование
        return None
    mapping, expected = {}, 1
    for column, value in cells:
        number = _as_int(value)
        if number == expected or (expected == 3 and number is not None and number > 3):
            mapping[number] = column
            expected = number + 1
        elif mapping:
            break
    return mapping if len(mapping) >= 3 else None


def parse_print_workbook(wb, warnings: list[str]) -> dict[str, Section]:
    """Разделы печатной формы. Раздел начинается заголовком «N.N. …», таблица – строкой нумерации граф,
    повтор нумерации после разрыва страницы продолжает ту же таблицу."""
    sections: dict[str, Section] = {}
    part_title = ""
    for name in wb.sheetnames:
        if not PRINT_SHEET.match(name.strip()) or name.strip() in TITLE_SHEETS:
            continue
        ws = wb[name]
        sheet = _Sheet(ws)
        spans = {(m.min_row, m.min_col): m.max_row for m in ws.merged_cells.ranges}
        current: dict | None = None
        consumed_until = 0
        for row in range(1, sheet.max_row + 1):
            texts = [v for _, v in sheet.row_cells(row, sheet.raw) if isinstance(v, str) and v.strip()]
            first = normalize_text(texts[0]) if texts else ""
            numbering = _numbering(sheet, row)
            if first.startswith("Раздел") and not numbering:
                part_title = first
                continue
            heading = PRINT_HEADING.match(first)
            if heading and not numbering:
                if current:
                    _finish_print_section(current, sections, warnings)
                current = {"code": heading.group(1), "title": " / ".join(t for t in (part_title, first) if t),
                           "units": None, "header_from": row + 1, "graphs": None, "rows": {}, "data": []}
                continue
            if current is None:
                continue
            units = next((normalize_text(v) for v in texts if "ОКЕИ" in v), None)
            if units and current["graphs"] is None:
                current["units"] = current["units"] or units
                current["header_from"] = row + 1
                continue
            if numbering:
                if current["graphs"] is None:
                    current["graphs"] = numbering
                    current["columns"] = _print_captions(sheet, current["header_from"], row, numbering)
                elif numbering == current["graphs"]:
                    pass  # повтор нумерации после разрыва страницы
                elif not (set(numbering) - {1, 2}) & set(current["columns"]):
                    # «Продолжение подраздела» – те же строки, следующие графы
                    current["graphs"] = numbering
                    current["columns"].update(_print_captions(sheet, current.get("last_data", row - 1) + 1, row, numbering))
                elif not current.get("closed"):
                    warnings.append(f"Лист «{name}», раздел {current['code']} – таблица с другой нумерацией граф пропущена")
                    current["closed"] = True
                continue
            graphs = current["graphs"]
            if graphs is None or current.get("closed") or row <= consumed_until:
                continue
            rowno_col = graphs[2]
            last = spans.get((row, rowno_col), row)
            parts = [sheet.raw[(r, c)] for r in range(row, last + 1) for c in range(graphs[1], rowno_col)
                     if isinstance(sheet.raw.get((r, c)), str) and sheet.raw[(r, c)].strip()]
            row_no = _as_int(sheet.raw.get((row, rowno_col)))
            consumed_until = last
            current["last_data"] = last
            if row_no is None:
                # Заголовок группы без номера входит в наименование следующей строки, как в бланке 2018 года
                current["prefix"] = current.get("prefix", []) + parts
                continue
            parts = current.pop("prefix", []) + parts
            current["rows"].setdefault(row_no, Row(no=row_no, name=normalize_text(" ".join(parts)), indent=0))
            for number, column in graphs.items():
                if number < 3:
                    continue
                raw = next((sheet.raw[(r, column)] for r in range(row, last + 1) if (r, column) in sheet.raw), None)
                current["data"].append((row_no, number, is_locked(ws.cell(row=row, column=column)), raw))
        if current:
            _finish_print_section(current, sections, warnings)
            current = None
    return sections


def _print_captions(sheet: _Sheet, start: int, num_row: int, graphs: dict[int, int]) -> dict[int, str]:
    columns = {}
    for number, column in graphs.items():
        if number < 3:
            continue
        parts: list[str] = []
        for row in range(start, num_row):
            value = sheet.filled.get((row, column))
            if isinstance(value, str) and normalize_text(value) and (not parts or parts[-1] != normalize_text(value)):
                parts.append(normalize_text(value))
        columns[number] = " / ".join(parts)
    return columns


def _finish_print_section(current: dict, sections: dict[str, Section], warnings: list[str]) -> None:
    if current["graphs"] is None or not current["rows"]:
        return
    code = current["code"]
    if code in sections:
        warnings.append(f"Раздел {code} встречается в книге дважды, второе вхождение пропущено")
        return
    section = Section(code=code, title=current["title"], units=current["units"], rows=current["rows"],
                      columns=current["columns"])
    data, seen = [], set()
    for item in current["data"]:
        if (item[0], item[1]) in seen:
            warnings.append(f"Раздел {code}, строка {item[0]}, графа {item[1]} встречается дважды, повтор пропущен")
            continue
        seen.add((item[0], item[1]))
        data.append(item)
    _apply_cells(section, data)
    sections[code] = section
