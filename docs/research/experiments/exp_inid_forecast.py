"""Эксперимент. Модели прогнозного ядра на истории вакансий архива ИНИД 2018–2021 по схеме рабочей системы.

python docs/research/experiments/exp_inid_forecast.py data/research/inid/inid_daily.csv [точек отсчёта] [последний день]
"""
import json
import sys
import warnings

import numpy as np
import pandas as pd
import psycopg
from psycopg.rows import dict_row

from dpo_monitor.db.embedded import EmbeddedPostgres
from dpo_monitor.forecast.evaluation import backtest_origins, metrics, run_backtest
from dpo_monitor.forecast.features import calendar_frame, daily_key_rate
from dpo_monitor.forecast.models import Context, GradientBoosting, Sarimax, SeasonalNaive

warnings.filterwarnings("ignore")
H = 28
# В архиве сбой публикации в мае–июне 2021
START = pd.Timestamp("2018-07-01")
LAST = pd.Timestamp(sys.argv[3]) if len(sys.argv) > 3 else pd.Timestamp("2021-04-25")

pg = EmbeddedPostgres(55432)
pg.port = json.load(open(pg.state_file))["port"]
with psycopg.connect(pg.dsn("dpo_monitor", superuser=True), row_factory=dict_row) as c:
    parents = {r["code"]: r["parent_code"] for r in c.execute("select code, parent_code from core.territories where kind = 'region'").fetchall()}
    cal_rows = c.execute("select day, day_type, is_workday from core.calendar_days where day between '2018-01-01' and '2021-12-31'").fetchall()
    rate_rows = c.execute("select rate_date as day, rate from core.key_rate where rate_date between '2017-06-01' and '2021-12-31'").fetchall()

daily = pd.read_csv(sys.argv[1], dtype={"region": str}, parse_dates=["day"])
daily = daily[(daily.day >= START) & (daily.day <= LAST)]
daily["fd"] = daily.region.map(parents)
index = pd.date_range(START, LAST, freq="D")


def to_series(part):
    return part.groupby("day")["dpo_vacancies"].sum().reindex(index, fill_value=0).astype(float)


series = {"RU": to_series(daily)}
for fd, part in daily.dropna(subset=["fd"]).groupby("fd"):
    series[fd] = to_series(part)
for region, part in daily.groupby("region"):
    y = to_series(part)
    if y.loc[LAST - pd.Timedelta(days=120):LAST].mean() >= 15:
        series[region] = y
print(f"рядов {len(series)}; РФ: в среднем {series['RU'].mean():.0f} ДПО-вакансий в день, за 2019 г. {series['RU'].loc['2019'].sum():,.0f}")

context = Context(calendar=calendar_frame(cal_rows, START.date(), (LAST + pd.Timedelta(days=H)).date()),
                  key_rate=daily_key_rate(rate_rows, START.date(), (LAST + pd.Timedelta(days=H)).date()))
origins = backtest_origins(LAST, H, count=int(sys.argv[2]) if len(sys.argv) > 2 else 12, step=14)
print("точки отсчёта:", origins[0].date(), "…", origins[-1].date())

models = [SeasonalNaive(), Sarimax(window_days=84), Sarimax(window_days=364), GradientBoosting(window_days=140), GradientBoosting(window_days=700)]
for m, suffix in zip(models, ["", "", "_364", "", "_700"]):
    m.code = m.code + suffix
bt = run_backtest(models, series, origins, H, context)
table = metrics(bt, series, origins[0])


def weekly_wape(frame):
    frame = frame.assign(week=(frame.horizon - 1) // 7)
    g = frame.groupby(["model", "series", "origin", "week"])[["actual", "yhat"]].sum()
    g["err"] = (g.yhat - g.actual).abs()
    return g.groupby("model").apply(lambda x: x.err.sum() / x.actual.sum())


def report(label, names):
    part = bt[bt.series.isin(names)]
    t = table[(table.bucket == "all") & (table.territory.isin(names))]
    daily_w = part.assign(err=(part.yhat - part.actual).abs()).groupby("model").apply(lambda x: x.err.sum() / x.actual.sum())
    week_w = weekly_wape(part)
    base_d, base_w = daily_w["seasonal_naive"], week_w["seasonal_naive"]
    print(f"\n{label} (рядов {len(names)})")
    for m in daily_w.index:
        print(f"  {m:18s} WAPE сутки {daily_w[m]:.3f} ({1 - daily_w[m] / base_d:+.1%})   WAPE недели {week_w[m]:.3f} ({1 - week_w[m] / base_w:+.1%})")


report("РФ", ["RU"])
report("Федеральные округа", [k for k in series if k.startswith("FD-")])
report("Субъекты", [k for k in series if k != "RU" and not k.startswith("FD-")])
report("Все ряды", list(series))
