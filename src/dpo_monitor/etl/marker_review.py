"""Проверка словаря признаков вакансий ручной разметкой.

Выборка стратифицирована по главному маркеру, вакансии без признаков делятся на пограничные и случайные.
Разметка слепая. Оценки переносятся на совокупность с весами слоёв, интервалы 95 % – бутстреп внутри слоёв.
"""
from __future__ import annotations

import random
import re
from collections import defaultdict

import numpy as np

BOOTSTRAP = 2000
LABELS = {"dpo": "ДПО", "training": "Профобучение или допуск", "none": "Нет требования", "unclear": "Неясно"}
CLASS = {"dpo": "D", "training": "T", "none": "N"}
# Слова, близкие к теме. Вакансия с ними без признака – вероятный пропуск словаря
NEAR = r"(обучени|курс|сертифик|удостовер|аттестац|допуск|квалификац|свидетельств|аккредит|корочк|переобуч|лицензи|стажировк)"
# Доли выборки по слоям
SHARES = {"D": 0.35, "T": 0.25, "near": 0.25, "rand": 0.15}
MIN_PER_STRATUM = 8

PHONE = re.compile(r"(\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

BASE = """
    from core.vacancies v
    join stg.trudvsem_vacancies s on s.vacancy_id = v.vacancy_id and s.date_modify = v.date_modify
   where v.duplicate_of is null and coalesce(s.requirements, s.duty, s.qualification) is not null
     and not (v.vacancy_id = any(%(exclude)s))
"""
NEAR_COND = f"mart.fold_case(concat_ws(' ', s.requirements, s.duty, s.qualification)) ~ '{NEAR}'"


def mask_contacts(text: str | None, limit: int = 2000) -> str:
    """Без контактов, длинный текст обрезается."""
    if not text:
        return ""
    text = EMAIL.sub("[e-mail]", PHONE.sub("[телефон]", text))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit] + " …"


def _markers(conn, column: str, condition: str, exclude: list[str]) -> list[str]:
    """Главные маркеры признака по убыванию частоты."""
    rows = conn.execute(
        f"select v.{column}[1] as marker, count(*) as n {BASE} and {condition} and v.{column} <> '{{}}' "
        "group by 1 order by n desc", {"exclude": exclude}).fetchall()
    return [r["marker"] for r in rows if r["marker"]]


def build_sample(conn, size: int, seed: int, exclude: list[str]) -> tuple[list[dict], dict]:
    """Стратифицированная выборка и размеры слоёв в совокупности."""
    dpo = _markers(conn, "dpo_markers", "v.requires_dpo", exclude)
    training = _markers(conn, "training_markers", "v.requires_training and not v.requires_dpo", exclude)
    plan: list[tuple[str, str, int]] = []
    for prefix, markers, column in (("D", dpo, "dpo_markers"), ("T", training, "training_markers")):
        if not markers:
            continue
        per = max(MIN_PER_STRATUM, round(size * SHARES[prefix] / len(markers)))
        flag = "v.requires_dpo" if prefix == "D" else "v.requires_training and not v.requires_dpo"
        for marker in markers:
            plan.append((f"{prefix}_{marker}", f"{flag} and v.{column}[1] = '{marker}'", per))
    no_flag = "not v.requires_dpo and not v.requires_training"
    plan.append(("N_near", f"{no_flag} and {NEAR_COND}", max(MIN_PER_STRATUM, round(size * SHARES["near"]))))
    plan.append(("N_rand", f"{no_flag} and not ({NEAR_COND})", max(MIN_PER_STRATUM, round(size * SHARES["rand"]))))

    conn.execute("select setseed(%s)", (seed % 10 ** 8 / 10 ** 8,))
    rows, strata = [], {}
    for stratum, condition, per in plan:
        population = conn.execute(f"select count(*) as n {BASE} and {condition}", {"exclude": exclude}).fetchone()["n"]
        if not population:
            continue
        part = conn.execute(
            f"select v.vacancy_id, v.dpo_markers, v.training_markers {BASE} and {condition} order by random() limit {per}",
            {"exclude": exclude}).fetchall()
        strata[stratum] = {"population": population, "sampled": len(part)}
        rows += [dict(r, stratum=stratum) for r in part]
    random.Random(seed).shuffle(rows)
    return rows, strata


def predicted(item: dict) -> str:
    """Решение словаря. При двух требованиях вакансия относится к ДПО, как в инструкции по разметке."""
    return "D" if item["dpo_markers"] else "T" if item["training_markers"] else "N"


def estimate(items: list[dict], strata: dict) -> dict:
    """Точность, полнота и доли признаков с весами слоёв."""
    groups = defaultdict(list)
    for item in items:
        if item.get("label") in CLASS and item["stratum"] in strata:
            groups[item["stratum"]].append(item)
    cells: dict[tuple[str, str], float] = defaultdict(float)
    for stratum, part in groups.items():
        weight = strata[stratum]["population"] / len(part)
        for item in part:
            cells[(predicted(item), CLASS[item["label"]])] += weight
    total = sum(cells.values())
    out: dict[str, float] = {}
    for cls, key in (("D", "dpo"), ("T", "training")):
        tp = cells[(cls, cls)]
        fp = sum(v for (p, t), v in cells.items() if p == cls and t != cls)
        fn = sum(v for (p, t), v in cells.items() if t == cls and p != cls)
        out |= {f"{key}_precision": tp / (tp + fp) if tp + fp else np.nan,
                f"{key}_recall": tp / (tp + fn) if tp + fn else np.nan,
                f"{key}_f1": 2 * tp / (2 * tp + fp + fn) if tp else np.nan,
                f"{key}_true_share": (tp + fn) / total if total else np.nan,
                f"{key}_flagged_share": (tp + fp) / total if total else np.nan}
    tp = sum(v for (p, t), v in cells.items() if p != "N" and t != "N")
    fp = sum(v for (p, t), v in cells.items() if p != "N" and t == "N")
    fn = sum(v for (p, t), v in cells.items() if p == "N" and t != "N")
    out |= {"any_precision": tp / (tp + fp) if tp + fp else np.nan,
            "any_recall": tp / (tp + fn) if tp + fn else np.nan}
    return out


def intervals(items: list[dict], strata: dict, seed: int = 1, draws: int = BOOTSTRAP) -> dict:
    """Интервалы 95 %, бутстреп внутри слоёв."""
    rng = np.random.default_rng(seed)
    groups = defaultdict(list)
    for item in items:
        if item.get("label") in CLASS and item["stratum"] in strata:
            groups[item["stratum"]].append(item)
    if not groups:
        return {}
    collected = defaultdict(list)
    for _ in range(draws):
        sample = [g[i] for g in groups.values() for i in rng.integers(0, len(g), len(g))]
        for key, value in estimate(sample, strata).items():
            collected[key].append(value)
    with np.errstate(invalid="ignore"):
        return {key: [round(float(np.nanpercentile(v, 2.5)), 6), round(float(np.nanpercentile(v, 97.5)), 6)]
                if np.any(np.isfinite(v)) else None for key, v in collected.items()}


def marker_precision(items: list[dict]) -> list[dict]:
    """Точность каждого маркера."""
    result = []
    for field, cls, feature in (("dpo_markers", "D", "ДПО"), ("training_markers", "T", "профобучение или допуск")):
        labelled = [i for i in items if i.get("label") in CLASS and predicted(i) == cls]
        for marker in sorted({m for i in labelled for m in i[field]}):
            hits = [i for i in labelled if marker in i[field]]
            if hits:
                result.append({"marker": marker, "feature": feature, "labelled": len(hits),
                               "precision": sum(CLASS[i["label"]] == cls for i in hits) / len(hits)})
    return sorted(result, key=lambda r: r["precision"])


def mistakes(items: list[dict]) -> list[dict]:
    """Расхождения словаря с разметкой."""
    kinds = {("D", "T"): "Отнесено к ДПО, на деле профобучение или допуск",
             ("D", "N"): "Ложное срабатывание ДПО",
             ("T", "D"): "Отнесено к профобучению, на деле ДПО",
             ("T", "N"): "Ложное срабатывание профобучения",
             ("N", "D"): "Пропущено требование ДПО",
             ("N", "T"): "Пропущено требование профобучения"}
    out = []
    for item in items:
        if item.get("label") not in CLASS:
            continue
        kind = kinds.get((predicted(item), CLASS[item["label"]]))
        if kind:
            out.append({"vacancy_id": item["vacancy_id"], "kind": kind, "stratum": item["stratum"],
                        "label": LABELS[item["label"]], "comment": item.get("comment"),
                        "dpo_markers": item["dpo_markers"], "training_markers": item["training_markers"]})
    return out


def _finite(values: dict) -> dict:
    """NaN заменяется на None для JSON."""
    return {key: (float(v) if v is not None and np.isfinite(v) else None) for key, v in values.items()}


def summary(items: list[dict], strata: dict, with_intervals: bool = True) -> dict:
    """Итог раунда."""
    labelled = [i for i in items if i.get("label")]
    counted = [i for i in labelled if i["label"] in CLASS]
    by_stratum = []
    for name, stratum in strata.items():
        part = [i for i in counted if i["stratum"] == name]
        by_stratum.append({"stratum": name, "population": stratum["population"], "sampled": stratum["sampled"],
                           "labelled": len(part),
                           **{key: sum(1 for i in part if i["label"] == key) for key in CLASS}})
    return {"total": len(items), "labelled": len(labelled), "counted": len(counted),
            "unclear": sum(1 for i in labelled if i["label"] == "unclear"),
            "population": sum(s["population"] for s in strata.values()),
            "estimate": _finite(estimate(counted, strata)) if counted else {},
            "intervals": intervals(counted, strata) if counted and with_intervals else {},
            "strata": by_stratum, "markers": marker_precision(counted), "mistakes": mistakes(counted)}
