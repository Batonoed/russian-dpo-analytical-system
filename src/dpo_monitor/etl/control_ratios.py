"""Контрольные соотношения из подписей бланка 1-ПК.

«сумма строк …» и «сумма граф …» дают равенство, «из суммы …» и «из строки (графы) …» – неравенство.
Сумма граф берётся только из подписи самой графы, подпись шапки группы относится к группе.
Правила исполняет meta.run_quality_checks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NUM = r"\d{1,2}"
DASH = r"[–\-—]"
LIST = rf"{NUM}(?:\s*{DASH}\s*{NUM})?(?:\s*(?:,|\sи\s)\s*{NUM}(?:\s*{DASH}\s*{NUM})?)*"
KIND_TITLES = {"rows_sum": "=", "cols_sum": "=", "row_le": "≤", "col_le": "≤"}


@dataclass
class ControlRatio:
    kind: str
    section_code: str
    target: int
    parts: list[int]
    source_text: str = field(default="")

    @property
    def is_rows(self) -> bool:
        return self.kind in ("rows_sum", "row_le")

    def code(self, version_id: int) -> str:
        section = self.section_code.replace(".", "_")
        return f"cr_v{version_id}_s{section}_{self.kind}_{self.target}"

    def expression(self) -> str:
        unit = "строка" if self.is_rows else "графа"
        units = "строк" if self.is_rows else "граф"
        parts = ", ".join(f"{p:02d}" if self.is_rows else str(p) for p in self.parts)
        target = f"{self.target:02d}" if self.is_rows else str(self.target)
        relation = KIND_TITLES[self.kind]
        if len(self.parts) == 1:
            return f"раздел {self.section_code}, {unit} {target} {relation} {unit} {parts}"
        return f"раздел {self.section_code}, {unit} {target} {relation} сумма {units} {parts}"


def expand(text: str) -> list[int]:
    numbers: list[int] = []
    for part in re.split(r"\s*,\s*|\s+и\s+", text.strip()):
        match = re.match(rf"({NUM})\s*{DASH}\s*({NUM})$", part.strip())
        if match:
            numbers += list(range(int(match.group(1)), int(match.group(2)) + 1))
        elif part.strip().isdigit():
            numbers.append(int(part.strip()))
    return list(dict.fromkeys(numbers))


def from_row_name(section_code: str, row_no: int, name: str) -> list[ControlRatio]:
    found = []
    match = re.search(rf"(из\s+)?сумм\w*\s+строк\s+({LIST})", name, re.I)
    if match:
        found.append(ControlRatio("row_le" if match.group(1) else "rows_sum", section_code, row_no,
                                  expand(match.group(2)), match.group(0)))
    match = re.search(rf"из\s+стр(?:оки|\.)?\s*({NUM})\b", name, re.I)
    if match:
        found.append(ControlRatio("row_le", section_code, row_no, [int(match.group(1))], match.group(0)))
    return [r for r in found if r.parts and r.target not in r.parts]


def from_column_caption(section_code: str, col_no: int, caption: str) -> list[ControlRatio]:
    found = []
    own = caption.rsplit(" / ", 1)[-1]
    match = re.search(rf"(из\s+)?сумм\w*\s+граф\s+({LIST})", own, re.I)
    if match:
        found.append(ControlRatio("col_le" if match.group(1) else "cols_sum", section_code, col_no,
                                  expand(match.group(2)), match.group(0)))
    else:
        match = re.search(rf"из\s+сумм\w*\s+граф\s+({LIST})", caption, re.I)
        if match:
            found.append(ControlRatio("col_le", section_code, col_no, expand(match.group(1)), match.group(0)))
    match = re.search(rf"из\s+граф\w*\s+({NUM})\b|из\s+гр\.\s*({NUM})\b", caption, re.I)
    if match:
        found.append(ControlRatio("col_le", section_code, col_no, [int(match.group(1) or match.group(2))], match.group(0)))
    return [r for r in found if r.parts and r.target not in r.parts]


def extract(rows: list[dict], columns: list[dict]) -> list[ControlRatio]:
    ratios: dict[tuple, ControlRatio] = {}
    for row in rows:
        for ratio in from_row_name(row["section_code"], row["row_no"], row["name"]):
            ratios.setdefault((ratio.kind, ratio.section_code, ratio.target), ratio)
    for column in columns:
        for ratio in from_column_caption(column["section_code"], column["col_no"], column["caption"]):
            ratios.setdefault((ratio.kind, ratio.section_code, ratio.target), ratio)
    return list(ratios.values())


def sync_rules(conn, version_id: int) -> tuple[int, int]:
    """Регистрирует правила версии бланка (идемпотентно). Возвращает число правил версии и новых."""
    rows = conn.execute("select section_code, row_no, name from core.form_rows where version_id = %s", (version_id,)).fetchall()
    columns = conn.execute("select section_code, col_no, caption from core.form_columns where version_id = %s",
                           (version_id,)).fetchall()
    existing_rows = {(r["section_code"], r["row_no"]) for r in rows}
    added = 0
    ratios = extract(rows, columns)
    for ratio in ratios:
        code = ratio.code(version_id)
        expression = ratio.expression()
        inserted = conn.execute(
            """insert into meta.quality_rules (code, name, check_type, target_object, description, severity, origin, params, creates_quarantine)
               values (%s, %s, 'control_ratio', 'core.form_1pk_values', %s, 'warning', 'form_caption', %s, true)
               on conflict (code) do nothing returning code""",
            (code, f"1-ПК {expression}",
             f"Извлечено из подписи бланка «{ratio.source_text}». Проверяется по всем территориям и годам версии бланка.",
             _json({"version_id": version_id, "section_code": ratio.section_code, "kind": ratio.kind,
                    "target": ratio.target, "parts": ratio.parts, "expression": expression})),
        ).fetchone()
        if inserted:
            added += 1
        if ratio.is_rows:
            links = [(ratio.target, "target")] + [(p, "part") for p in ratio.parts]
            for row_no, role in links:
                if (ratio.section_code, row_no) in existing_rows:
                    conn.execute(
                        """insert into meta.quality_rule_indicators (rule_code, version_id, section_code, row_no, role)
                           values (%s, %s, %s, %s, %s) on conflict do nothing""",
                        (code, version_id, ratio.section_code, row_no, role))
    return len(ratios), added


def _json(value):
    from psycopg.types.json import Jsonb

    return Jsonb(value)
