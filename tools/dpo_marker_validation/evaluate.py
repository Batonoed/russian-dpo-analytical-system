"""Оценка признака «требуется ДПО» по ручной разметке выборки make_sample.py.
Строгое определение – только ДПО, широкое – ДПО или профобучение. Оценки с весами слоёв, интервалы – бутстреп.

python tools/dpo_marker_validation/evaluate.py [размеченный.xlsx]
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font

HERE = Path(__file__).resolve().parents[2] / "docs" / "research" / "dpo_marker_validation"
STRICT, BROAD_EXTRA, NO, UNCLEAR = "ДПО", "Профобучение или допуск", "Нет требования", "Неясно"
BOOTSTRAP = 2000
TWO_SIGNS = {"round2", "round3", "round4"}      # раунды, где в ключе есть оба признака: ДПО и профобучение


def load(labeled: Path) -> tuple[list[dict], dict]:
    key = json.loads((labeled.parent / "sample_key.json").read_text(encoding="utf-8"))
    ws = load_workbook(labeled, read_only=True)["Разметка"]
    header = [c for c in next(ws.iter_rows(max_row=1, values_only=True))]
    col = {name: i for i, name in enumerate(header)}
    labels = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[col["№"]] is None:
            continue
        labels[int(row[col["№"]])] = {"label": (row[col["Метка"]] or "").strip(), "comment": row[col["Комментарий"]] or "",
                                      "job": row[col["Должность"]], "requirements": row[col["Требования к кандидату"]],
                                      "qualification": row[col["Квалификация"]], "duty": row[col["Обязанности"]]}
    rows = [dict(r, **labels.get(r["row"], {"label": ""})) for r in key["rows"]]
    final = decisions(labeled.parent)
    for r in rows:
        r["label"] = final.get(r["row"], r["label"])
    return rows, key["strata"]


def decisions(folder: Path) -> dict[int, str]:
    """Итоговые метки спорных вакансий: «Решение», пустое решение означает согласие с меткой по инструкции."""
    path = folder / "спорные_метки.xlsx"
    if not path.exists():
        return {}
    rows = load_workbook(path, read_only=True)["Спорные метки"].iter_rows(values_only=True)
    col = {name: i for i, name in enumerate(next(rows))}
    return {int(r[col["№"]]): (r[col["Решение"]] or r[col["Метка по инструкции"]]).strip() for r in rows if r[col["№"]] is not None}


def estimate(rows: list[dict], strata: dict, positive: set[str]) -> dict:
    """Точность, полнота и доля положительных с весами слоёв."""
    by = defaultdict(list)
    for r in rows:
        if r["label"] and r["label"] != UNCLEAR:
            by[r["stratum"]].append(r["label"] in positive)
    tp = fp = fn = 0.0
    for name, values in by.items():
        if not values:
            continue
        weight = strata[name]["population"] / len(values)
        pos = sum(values) * weight
        if name.startswith("F_"):
            tp += pos
            fp += (len(values) - sum(values)) * weight
        else:
            fn += pos
    population = sum(s["population"] for s in strata.values())
    flagged = sum(s["population"] for n, s in strata.items() if n.startswith("F_"))
    return {"precision": tp / (tp + fp) if tp + fp else np.nan, "recall": tp / (tp + fn) if tp + fn else np.nan,
            "true_share": (tp + fn) / population, "flagged_share": flagged / population,
            "f1": 2 * tp / (2 * tp + fp + fn) if tp else np.nan}


def bootstrap(rows: list[dict], strata: dict, positive: set[str], seed: int = 1) -> dict:
    rng = np.random.default_rng(seed)
    groups = defaultdict(list)
    for r in rows:
        if r["label"] and r["label"] != UNCLEAR:
            groups[r["stratum"]].append(r)
    draws = defaultdict(list)
    for _ in range(BOOTSTRAP):
        sample = [g[i] for g in groups.values() for i in rng.integers(0, len(g), len(g))]
        for k, v in estimate(sample, strata, positive).items():
            draws[k].append(v)
    return {k: (np.nanpercentile(v, 2.5), np.nanpercentile(v, 97.5)) for k, v in draws.items()}


def marker_precision(rows: list[dict], strata: dict, positive: set[str]) -> dict:
    """Точность каждого маркера."""
    result = {}
    markers = sorted({m for r in rows for m in r["markers"]})
    for marker in markers:
        num = den = 0.0
        count = 0
        for r in rows:
            if marker in r["markers"] and r["label"] and r["label"] != UNCLEAR:
                labeled_in_stratum = sum(1 for x in rows if x["stratum"] == r["stratum"] and x["label"] and x["label"] != UNCLEAR)
                weight = strata[r["stratum"]]["population"] / labeled_in_stratum
                num += weight * (r["label"] in positive)
                den += weight
                count += 1
        result[marker] = (num / den if den else np.nan, count)
    return result


def main() -> None:
    labeled = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "sample_for_labeling.xlsx"
    if json.loads((labeled.parent / "sample_key.json").read_text(encoding="utf-8")).get("round") in TWO_SIGNS:
        return main_round2(labeled)
    rows, strata = load(labeled)
    done = [r for r in rows if r["label"]]
    unclear = sum(1 for r in done if r["label"] == UNCLEAR)
    lines = [f"# Проверка признака «требуется ДПО»", "",
             f"Размечено {len(done)} из {len(rows)} (из них «Неясно» – {unclear}). Совокупность – "
             f"{sum(s['population'] for s in strata.values()):,} вакансий.", ""]
    lines += ["| Слой | В совокупности | Размечено | ДПО | Профобучение/допуск | Нет |", "|---|---|---|---|---|---|"]
    for name, s in strata.items():
        part = [r for r in done if r["stratum"] == name and r["label"] != UNCLEAR]
        cnt = lambda lab: sum(r["label"] == lab for r in part)  # noqa: E731
        lines.append(f"| {name} | {s['population']:,} | {len(part)} | {cnt(STRICT)} | {cnt(BROAD_EXTRA)} | {cnt(NO)} |")

    for title, positive in (("Строгое определение (только ДПО)", {STRICT}), ("Широкое определение (ДПО, профобучение, допуски)", {STRICT, BROAD_EXTRA})):
        est = estimate(rows, strata, positive)
        ci = bootstrap(rows, strata, positive)
        lines += ["", f"## {title}", "", "| Показатель | Оценка | 95 % интервал |", "|---|---|---|"]
        for key, name in (("precision", "Точность (доля верных среди найденных)"), ("recall", "Полнота (доля найденных среди всех)"),
                          ("f1", "F1"), ("true_share", "Доля таких вакансий в совокупности"),
                          ("flagged_share", "Доля вакансий с признаком системы")):
            low, high = ci.get(key, (np.nan, np.nan))
            interval = "–" if key == "flagged_share" else f"{low:.1%} … {high:.1%}"
            lines.append(f"| {name} | {est[key]:.1%} | {interval} |")
        lines += ["", "| Маркер | Точность | Размечено вакансий с маркером |", "|---|---|---|"]
        for marker, (value, count) in marker_precision(rows, strata, positive).items():
            lines.append(f"| {marker} | {value:.0%} | {count} |")

    text = "\n".join(lines) + "\n"
    (labeled.parent / "results.md").write_text(text, encoding="utf-8")
    print(text)
    write_errors(done, labeled.parent)


def write_errors(done: list[dict], folder: Path) -> None:
    """Ложные срабатывания и пропуски по строгому определению."""
    wb = Workbook()
    for title, cond in (("Ложные срабатывания", lambda r: r["stratum"].startswith("F_") and r["label"] == NO),
                        ("Не ДПО, а профобучение", lambda r: r["stratum"].startswith("F_") and r["label"] == BROAD_EXTRA),
                        ("Пропуски", lambda r: r["stratum"].startswith("N_") and r["label"] == STRICT)):
        ws = wb.create_sheet(title)
        ws.append(["№", "Маркеры", "Комментарий", "Должность", "Требования", "Квалификация", "Обязанности"])
        for r in (x for x in done if cond(x)):
            ws.append([r["row"], ", ".join(r["markers"]), r["comment"], r["job"], r["requirements"], r["qualification"], r["duty"]])
        for letter, width in zip("ABCDEFG", (6, 26, 24, 26, 70, 40, 60)):
            ws.column_dimensions[letter].width = width
        for row in ws.iter_rows():
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        for cell in ws[1]:
            cell.font = Font(bold=True)
    del wb["Sheet"]
    wb.save(folder / "errors.xlsx")


# Раунд 2, два признака
CLASS = {STRICT: "D", BROAD_EXTRA: "T", NO: "N"}


def predicted(r: dict) -> str:
    """ДПО важнее профобучения, как при разметке."""
    return "D" if r["markers"] else "T" if r.get("training_markers") else "N"


def estimate3(rows: list[dict], strata: dict) -> dict:
    """Точность, полнота и доли каждого признака."""
    groups = defaultdict(list)
    for r in rows:
        if r["label"] in CLASS:
            groups[r["stratum"]].append(r)
    cells = defaultdict(float)
    for name, items in groups.items():
        weight = strata[name]["population"] / len(items)
        for r in items:
            cells[(predicted(r), CLASS[r["label"]])] += weight
    total = sum(cells.values()) or np.nan
    out = {}
    for cls, key in (("D", "dpo"), ("T", "training")):
        tp = cells[(cls, cls)]
        fp = sum(v for (p, t), v in cells.items() if p == cls and t != cls)
        fn = sum(v for (p, t), v in cells.items() if t == cls and p != cls)
        out |= {f"{key}_precision": tp / (tp + fp) if tp + fp else np.nan, f"{key}_recall": tp / (tp + fn) if tp + fn else np.nan,
                f"{key}_f1": 2 * tp / (2 * tp + fp + fn) if tp else np.nan,
                f"{key}_true_share": (tp + fn) / total, f"{key}_flagged_share": (tp + fp) / total}
    tp = sum(v for (p, t), v in cells.items() if p != "N" and t != "N")
    fp = sum(v for (p, t), v in cells.items() if p != "N" and t == "N")
    fn = sum(v for (p, t), v in cells.items() if p == "N" and t != "N")
    out |= {"any_precision": tp / (tp + fp) if tp + fp else np.nan, "any_recall": tp / (tp + fn) if tp + fn else np.nan}
    return out


def bootstrap3(rows: list[dict], strata: dict, seed: int = 1) -> dict:
    rng = np.random.default_rng(seed)
    groups = defaultdict(list)
    for r in rows:
        if r["label"] in CLASS:
            groups[r["stratum"]].append(r)
    draws = defaultdict(list)
    for _ in range(BOOTSTRAP):
        sample = [g[i] for g in groups.values() for i in rng.integers(0, len(g), len(g))]
        for k, v in estimate3(sample, strata).items():
            draws[k].append(v)
    return {k: (np.nanpercentile(v, 2.5), np.nanpercentile(v, 97.5)) for k, v in draws.items()}


def main_round2(labeled: Path) -> None:
    out = labeled.parent
    rows, strata = load(labeled)
    done = [r for r in rows if r["label"]]
    unclear = sum(1 for r in done if r["label"] == UNCLEAR)
    lines = ["# Контрольная проверка признаков «требуется ДПО» и «требуется профобучение или допуск»", "",
             f"Размечено {len(done)} из {len(rows)} (из них «Неясно» – {unclear}). Совокупность – "
             f"{sum(s['population'] for s in strata.values()):,} вакансий. Вакансии первого раунда (по ним настраивался "
             "словарь) в выборку не входили.", "",
             "| Слой | В совокупности | Размечено | ДПО | Профобучение/допуск | Нет |", "|---|---|---|---|---|---|"]
    for name, s in strata.items():
        part = [r for r in done if r["stratum"] == name and r["label"] != UNCLEAR]
        cnt = lambda lab: sum(r["label"] == lab for r in part)  # noqa: E731
        lines.append(f"| {name} | {s['population']:,} | {len(part)} | {cnt(STRICT)} | {cnt(BROAD_EXTRA)} | {cnt(NO)} |")
    est, ci = estimate3(rows, strata), bootstrap3(rows, strata)
    for key, title in (("dpo", "Признак «требуется ДПО»"), ("training", "Признак «требуется профобучение или допуск»")):
        lines += ["", f"## {title}", "", "| Показатель | Оценка | 95 % интервал |", "|---|---|---|"]
        for metric, name in (("precision", "Точность"), ("recall", "Полнота"), ("f1", "F1"),
                             ("true_share", "Доля таких вакансий в совокупности"), ("flagged_share", "Доля вакансий с признаком системы")):
            low, high = ci[f"{key}_{metric}"]
            lines.append(f"| {name} | {est[f'{key}_{metric}']:.1%} | {low:.1%} … {high:.1%} |")
    low, high = ci["any_precision"]
    lines += ["", "## Любое требование обучения", "", f"Точность {est['any_precision']:.1%} ({low:.1%} … {high:.1%}), "
              f"полнота {est['any_recall']:.1%} ({ci['any_recall'][0]:.1%} … {ci['any_recall'][1]:.1%})."]
    lines += ["", "## Точность маркеров", "", "| Маркер | Признак | Точность | Размечено вакансий с маркером |", "|---|---|---|---|"]
    labeled_rows = [r for r in done if r["label"] in CLASS]
    for field, cls, title in (("markers", "D", "ДПО"), ("training_markers", "T", "профобучение")):
        for marker in sorted({m for r in labeled_rows for m in r.get(field, [])}):
            hits = [r for r in labeled_rows if marker in r.get(field, []) and predicted(r) == cls]
            if hits:
                lines.append(f"| {marker} | {title} | {sum(CLASS[r['label']] == cls for r in hits) / len(hits):.0%} | {len(hits)} |")
    text = "\n".join(lines) + "\n"
    (out / "results.md").write_text(text, encoding="utf-8")
    print(text)

    wb = Workbook()
    for title, cond in (("Ложные ДПО", lambda r: predicted(r) == "D" and r["label"] != STRICT),
                        ("Ложные профобучение", lambda r: predicted(r) == "T" and r["label"] != BROAD_EXTRA),
                        ("Пропуски", lambda r: predicted(r) == "N" and r["label"] in (STRICT, BROAD_EXTRA))):
        ws = wb.create_sheet(title)
        ws.append(["№", "Метка", "Маркеры ДПО", "Маркеры профобучения", "Комментарий", "Должность", "Требования", "Квалификация", "Обязанности"])
        for r in (x for x in labeled_rows if cond(x)):
            ws.append([r["row"], r["label"], ", ".join(r["markers"]), ", ".join(r.get("training_markers", [])), r["comment"],
                       r["job"], r["requirements"], r["qualification"], r["duty"]])
        for letter, width in zip("ABCDEFGHI", (6, 20, 22, 22, 24, 26, 70, 40, 60)):
            ws.column_dimensions[letter].width = width
        for row in ws.iter_rows():
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        for cell in ws[1]:
            cell.font = Font(bold=True)
    del wb["Sheet"]
    wb.save(out / "errors.xlsx")


if __name__ == "__main__":
    main()
