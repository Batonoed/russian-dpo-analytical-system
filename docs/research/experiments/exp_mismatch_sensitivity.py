"""Эксперимент. Чувствительность индекса несоответствия обучения спросу к допущениям методики
(сопоставление с ОКВЭД, окно спроса, вид программ, медицинские должности, отраслевая практика).

python docs/research/experiments/exp_mismatch_sensitivity.py (с DPO_HOME dev-экземпляра)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
from psycopg.rows import dict_row
from scipy.stats import spearmanr

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from dpo_monitor import paths  # noqa: E402
from dpo_monitor.db.embedded import EmbeddedPostgres  # noqa: E402

assert str(paths.runtime_root()).endswith("DPOMonitorDev"), "эксперимент – только на dev-экземпляре"
OUT = Path(__file__).resolve().parents[1] / "mismatch_sensitivity.md"

# Функциональные сферы не определяют отрасль работодателя
FUNCTIONAL = ["Бухгалтерия, налоги, управленческий учет", "Юриспруденция", "Консалтинг, стратегическое развитие, управление",
              "Маркетинг, реклама, PR", "Административная работа, секретариат, АХО", "Безопасность, службы охраны",
              "Кадровая служба, управление персоналом", "Информационные технологии, телекоммуникации, связь",
              "Рабочие специальности", "Работы, не требующие квалификации", "Высший менеджмент"]
MIN_DEMAND = 100  # как в рейтинге системы

pg = EmbeddedPostgres(55440)
started_here = not pg.is_running()
pg.start()
try:
    with psycopg.connect(pg.dsn("dpo_monitor", superuser=True), row_factory=dict_row) as c:
        vac = pd.DataFrame(c.execute(
            """select v.vacancy_id, v.territory_code, t.parent_code as district, v.creation_date, v.specialisation,
                      v.employer_inn, v.requires_dpo, v.dpo_markers, s.okved_row_no
                 from core.vacancies_effective v
                 join core.territories t on t.code = v.territory_code and t.kind = 'region'
                 left join core.specialisation_okved s on s.specialisation = v.specialisation
                where v.creation_date is not null""").fetchall())
        train = pd.DataFrame(c.execute(
            """select territory_code, okved_row_no, program_type, trained::float8 as trained
                 from mart.training_okved where year = (select max(year) from mart.training_okved)""").fetchall())
        okved = {r["row_no"]: f"{r['okved_section']} {r['name']}" for r in
                 c.execute("select row_no, okved_section, name from mart.dim_okved").fetchall()}
        state = c.execute("select demand_from, demand_to, collection_start_day, training_year from mart.data_status").fetchone()
finally:
    if started_here:
        pg.stop()

vac["creation_date"] = pd.to_datetime(vac.creation_date)
demand_to = pd.Timestamp(state["demand_to"])
regions = sorted(set(train.territory_code) & set(vac.territory_code))


def employer_mapping(v: pd.DataFrame) -> pd.Series:
    """Раздел по работодателю – самый частый раздел его отраслевых вакансий."""
    industry = v[~v.specialisation.isin(FUNCTIONAL) & v.okved_row_no.notna() & v.employer_inn.notna()]
    mode = industry.groupby("employer_inn").okved_row_no.agg(lambda s: s.value_counts().index[0])
    by_employer = v.employer_inn.map(mode)
    return by_employer.fillna(v.okved_row_no)


vac["okved_employer"] = employer_mapping(vac)
covered = vac.employer_inn.map(vac[~vac.specialisation.isin(FUNCTIONAL)].groupby("employer_inn").size()).notna()


def index_table(demand: pd.DataFrame, okved_col: str, training: pd.DataFrame, exclude=()) -> pd.DataFrame:
    """Индекс по субъектам и РФ, раздел наибольшего дефицита."""
    d = demand[demand[okved_col].notna() & ~demand[okved_col].isin(exclude)]
    dem = d.groupby(["territory_code", okved_col]).size().rename("demand")
    dem.index.names = ["territory_code", "okved_row_no"]
    tr = training[~training.okved_row_no.isin(exclude)].groupby(["territory_code", "okved_row_no"]).trained.sum()
    rows = []
    for code in regions + ["RU"]:
        if code == "RU":
            dv = dem.groupby(level=1).sum()
            tv = tr.groupby(level=1).sum()
        else:
            dv = dem.xs(code, level=0) if code in dem.index.get_level_values(0) else pd.Series(dtype=float)
            tv = tr.xs(code, level=0) if code in tr.index.get_level_values(0) else pd.Series(dtype=float)
        grid = sorted(set(okved) - set(exclude))
        dv, tv = dv.reindex(grid, fill_value=0), tv.reindex(grid, fill_value=0)
        if dv.sum() == 0 or tv.sum() == 0:
            continue
        gap = dv / dv.sum() - tv / tv.sum()
        rows.append({"code": code, "demand": int(dv.sum()), "index": 0.5 * gap.abs().sum(), "top_deficit": int(gap.idxmax())})
    return pd.DataFrame(rows).set_index("code")


def relative_table(demand: pd.DataFrame, okved_col: str, training: pd.DataFrame, exclude=()) -> pd.DataFrame:
    """Относительный индекс. Спрос перевзвешивается общероссийским соотношением, отраслевая практика исключается."""
    d = demand[demand[okved_col].notna() & ~demand[okved_col].isin(exclude)]
    dem = d.groupby(["territory_code", okved_col]).size().astype(float)
    dem.index.names = ["territory_code", "okved_row_no"]
    tr = training[~training.okved_row_no.isin(exclude)].groupby(["territory_code", "okved_row_no"]).trained.sum()
    grid = sorted(set(okved) - set(exclude))
    d_ru, t_ru = dem.groupby(level=1).sum().reindex(grid, fill_value=0), tr.groupby(level=1).sum().reindex(grid, fill_value=0)
    ratio = (t_ru / t_ru.sum()) / (d_ru / d_ru.sum())
    ratio = ratio.replace([np.inf], np.nan).fillna(0)
    rows = []
    for code in regions:
        dv = dem.xs(code, level=0).reindex(grid, fill_value=0) if code in dem.index.get_level_values(0) else None
        tv = tr.xs(code, level=0).reindex(grid, fill_value=0) if code in tr.index.get_level_values(0) else None
        if dv is None or tv is None or dv.sum() == 0 or tv.sum() == 0:
            continue
        adj = dv * ratio
        gap = adj / adj.sum() - tv / tv.sum()
        rows.append({"code": code, "demand": int(dv.sum()), "index": 0.5 * gap.abs().sum(), "top_deficit": int(gap.idxmax())})
    rows.append({"code": "RU", "demand": int(d_ru.sum()), "index": 0.0, "top_deficit": int(grid[0])})
    return pd.DataFrame(rows).set_index("code")


def compare(base: pd.DataFrame, alt: pd.DataFrame) -> dict:
    b = base.drop("RU")
    a = alt.drop("RU", errors="ignore")
    common = b.index.intersection(a.index)
    b_rank = b[b.demand >= MIN_DEMAND]["index"].rank(ascending=False)
    a_rank = a[a.demand >= MIN_DEMAND]["index"].rank(ascending=False)
    top_b, top_a = set(b_rank[b_rank <= 10].index), set(a_rank[a_rank <= 10].index)
    return {"ru": alt.loc["RU", "index"], "spearman": spearmanr(b.loc[common, "index"], a.loc[common, "index"]).statistic,
            "mean_abs": (a.loc[common, "index"] - b.loc[common, "index"]).abs().mean(),
            "top10": len(top_a & top_b), "same_deficit": (a.loc[common, "top_deficit"] == b.loc[common, "top_deficit"]).mean(),
            "ru_deficit": okved[alt.loc["RU", "top_deficit"]]}


window = lambda days: vac[vac.requires_dpo & (vac.creation_date > demand_to - pd.Timedelta(days=days))  # noqa: E731
                          & (vac.creation_date <= demand_to)]
dpo365 = window(365)
no_med = dpo365[dpo365.dpo_markers.map(lambda m: any(x != "медицинская_должность" for x in m))]
since_collection = vac[vac.requires_dpo & (vac.creation_date >= pd.Timestamp(state["collection_start_day"]) - pd.Timedelta(days=28))
                       & (vac.creation_date <= demand_to)]
functional_off = dpo365.assign(okved_func_off=dpo365.okved_row_no.where(~dpo365.specialisation.isin(FUNCTIONAL)))

base = index_table(dpo365, "okved_row_no", train)
variants = [
    ("A1. Функциональные сферы исключены", index_table(functional_off, "okved_func_off", train)),
    ("A2. Раздел по работодателю (по его отраслевым вакансиям)", index_table(dpo365, "okved_employer", train)),
    ("B1. Спрос за 90 дней", index_table(window(90), "okved_row_no", train)),
    ("B2. Спрос за 180 дней", index_table(window(180), "okved_row_no", train)),
    ("B3. Спрос с начала ежедневного сбора (−28 дней)", index_table(since_collection, "okved_row_no", train)),
    ("C1. Обучение – только повышение квалификации", index_table(dpo365, "okved_row_no", train[train.program_type == "ПК"])),
    ("C2. Обучение – только переподготовка", index_table(dpo365, "okved_row_no", train[train.program_type == "ПП"])),
    ("D. Без правила «медицинская должность»", index_table(no_med, "okved_row_no", train)),
    ("E. Без здравоохранения (Q) и образования (P)", index_table(dpo365, "okved_row_no", train, exclude=(17, 18))),
]

lines = ["# Чувствительность индекса несоответствия к допущениям методики", "",
         f"Обучение – 1-ПК {state['training_year']}, спрос – ДПО-вакансии {dpo365.creation_date.min():%d.%m.%Y}–{demand_to:%d.%m.%Y} "
         f"({len(dpo365):,} вакансий, субъектов {len(regions)}). Рейтинг – субъекты с ≥ {MIN_DEMAND} ДПО-вакансий.", "",
         f"Сопоставление по работодателю (A2) определено для {covered[vac.requires_dpo].mean():.0%} ДПО-вакансий, "
         f"функциональные сферы – {dpo365.specialisation.isin(FUNCTIONAL).mean():.0%} ДПО-вакансий за 365 дней.", "",
         f"Базовый вариант. Индекс РФ **{base.loc['RU', 'index']:.3f}**, раздел наибольшего дефицита – {okved[base.loc['RU', 'top_deficit']]}.", "",
         "| Вариант | Индекс РФ | Спирмен по субъектам | Ср. изменение индекса субъекта | Общих в первой десятке | Тот же раздел дефицита | Дефицит РФ |",
         "|---|---|---|---|---|---|---|"]
for name, table in variants:
    r = compare(base, table)
    lines.append(f"| {name} | {r['ru']:.3f} | {r['spearman']:.2f} | {r['mean_abs']:.3f} | {r['top10']} из 10 | "
                 f"{r['same_deficit']:.0%} | {r['ru_deficit']} |")

dv = dpo365.groupby("okved_row_no").size()
tv = train.groupby("okved_row_no").trained.sum()
grid = sorted(okved)
gap = (dv.reindex(grid, fill_value=0) / dv.sum() - tv.reindex(grid, fill_value=0) / tv.sum()).sort_values()
lines += ["", "Разрывы по разделам (РФ, базовый вариант, плюс означает, что спрос опережает обучение), п. п.", "",
          "| Раздел | Доля спроса | Доля обучения | Разрыв |", "|---|---|---|---|"]
for row in list(gap.index[:4]) + list(gap.index[-5:]):
    lines.append(f"| {okved[row]} | {dv.get(row, 0) / dv.sum():.1%} | {tv.get(row, 0) / tv.sum():.1%} | {gap[row] * 100:+.1f} |")

rel = relative_table(dpo365, "okved_row_no", train)
rel_variants = [
    ("A1. Функциональные сферы исключены", relative_table(functional_off, "okved_func_off", train)),
    ("A2. Раздел по работодателю", relative_table(dpo365, "okved_employer", train)),
    ("B1. Спрос за 90 дней", relative_table(window(90), "okved_row_no", train)),
    ("B3. Спрос с начала ежедневного сбора (−28 дней)", relative_table(since_collection, "okved_row_no", train)),
    ("C1. Обучение – только ПК", relative_table(dpo365, "okved_row_no", train[train.program_type == "ПК"])),
    ("D. Без правила «медицинская должность»", relative_table(no_med, "okved_row_no", train)),
    ("E. Без здравоохранения (Q) и образования (P)", relative_table(dpo365, "okved_row_no", train, exclude=(17, 18))),
]
b, r_ = base.drop("RU"), rel.drop("RU")
common = b.index.intersection(r_.index)
lines += ["", "## Относительный индекс (структура субъекта против общероссийской)", "",
          "Спрос субъекта перевзвешивается общероссийским отношением долей обучения и спроса по разделу. По РФ индекс равен нулю, "
          "а различия практики составления вакансий, общие для всех субъектов, исключаются.", "",
          f"Связь с базовым индексом, Спирмен {spearmanr(b.loc[common, 'index'], r_.loc[common, 'index']).statistic:.2f}. "
          f"Индекс субъектов – медиана {r_['index'].median():.3f}, диапазон {r_['index'].min():.3f}–{r_['index'].max():.3f}.", "",
          "| Вариант | Спирмен по субъектам | Ср. изменение индекса субъекта | Общих в первой десятке | Тот же раздел дефицита |",
          "|---|---|---|---|---|"]
for name, table in rel_variants:
    r = compare(rel, table)
    lines.append(f"| {name} | {r['spearman']:.2f} | {r['mean_abs']:.3f} | {r['top10']} из 10 | {r['same_deficit']:.0%} |")
top = r_[r_.demand >= MIN_DEMAND].sort_values("index", ascending=False)
names = {c: n for c, n in zip(vac.territory_code, vac.territory_code)}
lines += ["", "Первая десятка по относительному индексу (код субъекта, индекс, раздел наибольшего дефицита) – " +
          "; ".join(f"{c} {v:.2f} ({okved[d].split(' ')[0]})" for c, v, d in zip(top.index[:10], top["index"][:10], top.top_deficit[:10]))]

# Обеспеченность внутри раздела для пар субъект × раздел с достаточным спросом
MIN_CELL = 30


def coverage(demand: pd.DataFrame, okved_col: str, training: pd.DataFrame) -> pd.Series:
    d = demand[demand[okved_col].notna()].groupby(["territory_code", okved_col]).size().astype(float)
    d.index.names = ["territory_code", "okved_row_no"]
    t = training.groupby(["territory_code", "okved_row_no"]).trained.sum()
    cells = pd.concat([d.rename("d"), t.rename("t")], axis=1).dropna()
    cells = cells[cells.d >= MIN_CELL]
    # база – медиана субъектов, так как свод по РФ смещён Москвой
    ratio = cells.t / cells.d
    base_ratio = ratio.groupby(level=1).median()
    rel = ratio / base_ratio.reindex(cells.index.get_level_values(1)).values
    return np.log2(rel.replace(0, np.nan)).dropna()


cov = coverage(dpo365, "okved_row_no", train)
lines += ["", "## Обеспеченность обучением внутри раздела", "",
          f"log2(обученных на одну ДПО-вакансию в субъекте / медиана субъектов по разделу) для пар субъект × раздел с ≥ {MIN_CELL} ДПО-вакансий "
          f"({len(cov)} пар, разделы {', '.join(sorted({okved[i].split(' ')[0] for i in cov.index.get_level_values(1)}))}). "
          "−1 – вдвое меньше обученных на вакансию, чем в типичном субъекте.", "",
          "| Вариант | Спирмен по парам | Общих пар | Совпадает знак (дефицит/избыток) |", "|---|---|---|---|"]
for name, alt in (("A1. Функциональные сферы исключены", coverage(functional_off, "okved_func_off", train)),
                  ("A2. Раздел по работодателю", coverage(dpo365, "okved_employer", train)),
                  ("B1. Спрос за 90 дней", coverage(window(90), "okved_row_no", train)),
                  ("B3. Спрос с начала ежедневного сбора (−28 дней)", coverage(since_collection, "okved_row_no", train)),
                  ("C1. Обучение – только ПК", coverage(dpo365, "okved_row_no", train[train.program_type == "ПК"])),
                  ("D. Без правила «медицинская должность»", coverage(no_med, "okved_row_no", train))):
    common = cov.index.intersection(alt.index)
    lines.append(f"| {name} | {spearmanr(cov[common], alt[common]).statistic:.2f} | {len(common)} | "
                 f"{(np.sign(cov[common]) == np.sign(alt[common])).mean():.0%} |")
q = cov.xs(18, level=1).sort_values()
lines += ["", f"Здравоохранение (Q), {len(q)} субъектов – медиана {q.median():+.2f}, межквартильный размах {q.quantile(.25):+.2f} … {q.quantile(.75):+.2f}. "
          f"наименьшая обеспеченность – {', '.join(f'{c} ({v:+.1f})' for c, v in q.head(5).items())}; "
          f"наибольшая – {', '.join(f'{c} ({v:+.1f})' for c, v in q.tail(5).items())}."]

text = "\n".join(lines) + "\n"
print(text)
OUT.write_text(text, encoding="utf-8")
