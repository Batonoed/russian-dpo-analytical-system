"""Эксперимент. Годовой прогноз числа обученных по 1-ПК (2019–2025) по субъектам и разделам ОКВЭД,
точки отсчёта 2022–2024.
"""
import json
import warnings

import numpy as np
import pandas as pd
import psycopg
from psycopg.rows import dict_row
from sklearn.ensemble import HistGradientBoostingRegressor

from dpo_monitor.db.embedded import EmbeddedPostgres

warnings.filterwarnings("ignore")
pg = EmbeddedPostgres(55432)
pg.port = json.load(open(pg.state_file))["port"]
with psycopg.connect(pg.dsn("dpo_monitor", superuser=True), row_factory=dict_row) as c:
    rows = c.execute(
        """select t.year, t.territory_code, d.kind, t.okved_row_no, t.program_type, t.trained::float8 as trained, t.programs::float8 as programs
             from mart.training_okved t join mart.dim_territory d on d.code = t.territory_code""").fetchall()
df = pd.DataFrame(rows)
print("годы:", sorted(df.year.unique()), "строк:", len(df))


def panel(level: str) -> pd.DataFrame:
    regions = df[df.kind == "region"]
    if level == "region":
        p = regions.groupby(["territory_code", "year"]).trained.sum().unstack("year")
    elif level == "region_type":
        p = regions.groupby(["territory_code", "program_type", "year"]).trained.sum().unstack("year")
    elif level == "region_okved":
        p = regions.groupby(["territory_code", "okved_row_no", "year"]).trained.sum().unstack("year")
    elif level == "ru_okved":
        p = df[df.territory_code == "RU"].groupby(["okved_row_no", "year"]).trained.sum().unstack("year")
    return p.fillna(0.0)


def gbm_forecast(p: pd.DataFrame, origin: int) -> np.ndarray:
    """Общая модель логарифма y[t+1]/y[t] по истории до t."""
    years = [y for y in p.columns if y <= origin]
    X, Y = [], []

    def feats(frame, t):
        y0, y1 = frame[t], frame[t - 1]
        y2 = frame[t - 2] if (t - 2) in frame.columns else y1
        tot0, tot1 = frame[t].sum(), frame[t - 1].sum()
        return np.column_stack([np.log1p(y0), np.log1p(y0) - np.log1p(y1), np.log1p(y1) - np.log1p(y2),
                                np.full(len(frame), np.log(tot0 / tot1)), np.log1p(y0) - np.log1p(frame[t].mean()),
                                np.full(len(frame), t == 2020)])

    for t in years[1:-1]:
        if t - 1 not in p.columns:
            continue
        mask = p[t] > 0
        X.append(feats(p, t)[mask.to_numpy()])
        Y.append((np.log1p(p[t + 1]) - np.log1p(p[t]))[mask].to_numpy())
    model = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.05, max_depth=3, min_samples_leaf=20, l2_regularization=1.0)
    model.fit(np.vstack(X), np.concatenate(Y))
    return np.expm1(np.log1p(p[origin].to_numpy()) + model.predict(feats(p, origin)))


def models(p: pd.DataFrame, origin: int) -> dict[str, np.ndarray]:
    last, prev = p[origin].to_numpy(), p[origin - 1].to_numpy()
    total_growth = p[origin].sum() / p[origin - 1].sum()
    out = {
        "naive (прошлый год)": last,
        "среднее 2 лет": (last + prev) / 2,
        "общий рост РФ": last * total_growth,
        "затухающий тренд ряда": last * np.clip(np.where(prev > 0, last / np.where(prev > 0, prev, 1), 1.0), 0.5, 2.0) ** 0.5,
    }
    out["бустинг (панель)"] = gbm_forecast(p, origin)
    return out


def evaluate(level: str, origins=(2022, 2023, 2024), min_size=50):
    p = panel(level)
    errs, actual_total = {}, 0.0
    apes = {}
    for o in origins:
        keep = p[o] >= min_size
        truth = p.loc[keep, o + 1].to_numpy()
        actual_total += truth.sum()
        for name, f in models(p, o).items():
            f = np.maximum(f[keep.to_numpy()], 0)
            errs[name] = errs.get(name, 0.0) + np.abs(f - truth).sum()
            apes.setdefault(name, []).extend((np.abs(f - truth) / np.maximum(truth, 1)).tolist())
    base = errs["naive (прошлый год)"]
    print(f"\n{level}: рядов {int((p[origins[-1]] >= min_size).sum())}, точки отсчёта {origins}")
    for name in errs:
        print(f"  {name:24s} WAPE {errs[name] / actual_total:.3f}  медианная APE {np.median(apes[name]):.3f}  против наивной {1 - errs[name] / base:+.1%}")


totals = df[df.territory_code == "RU"].groupby("year").trained.sum()
print("РФ, обучено по ДПО (сумма разделов ОКВЭД):", {int(k): int(v) for k, v in totals.items()})
for level in ("ru_okved", "region", "region_type", "region_okved"):
    evaluate(level)
