"""Эксперимент. Поправка истории вакансий на смещение выжившего, проверка на архиве ИНИД.
Наблюдаемый ряд на «срезе» делится на кривую дожития, оценённую до среза, и сравнивается с истинным.

python docs/research/experiments/exp_survivorship.py data/research/inid/vacancy_versions.tsv.gz
"""
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

SNAPSHOT = pd.Timestamp("2021-04-25")   # «срез» до сбоя публикации в мае 2021
MAX_AGE = 365


def vacancies(path: str) -> pd.DataFrame:
    con = duckdb.connect()
    con.execute("set memory_limit = '3GB'")
    return con.execute(f"""
        select min(try_cast(date_creation as date)) as created,
               max(try_cast(date_inactivation as date)) as inactivated,
               bool_or(dpo_markers is not null and dpo_markers <> '') as dpo
          from read_csv('{Path(path).as_posix()}', delim='\t', header=true, all_varchar=true, quote='')
         where identifier is not null and identifier <> ''
         group by identifier""").df()


def survival(frame: pd.DataFrame, snapshot: pd.Timestamp, window_days: int = 365) -> pd.Series:
    """Каплан – Майер по данным, доступным на срезе."""
    part = frame[(frame.created > snapshot - pd.Timedelta(days=window_days)) & (frame.created <= snapshot)].copy()
    closed = part.inactivated.notna() & (part.inactivated <= snapshot)
    days = np.where(closed, (part.inactivated - part.created).dt.days, (snapshot - part.created).dt.days)
    table = pd.DataFrame({"days": np.clip(days, 0, None), "closed": closed.to_numpy()})
    counts = table.groupby("days")["closed"].agg(["sum", "count"]).sort_index()
    at_risk = counts["count"][::-1].cumsum()[::-1]
    curve = np.cumprod(1 - counts["sum"] / at_risk)
    return curve.reindex(range(0, MAX_AGE + 1)).ffill().fillna(1.0)


def series_by_day(frame: pd.DataFrame, snapshot: pd.Timestamp) -> pd.DataFrame:
    part = frame[(frame.created > snapshot - pd.Timedelta(days=MAX_AGE)) & (frame.created <= snapshot) & frame.dpo]
    truth = part.groupby("created").size()
    open_now = part[part.inactivated.isna() | (part.inactivated > snapshot)]
    observed = open_now.groupby("created").size()
    index = pd.date_range(snapshot - pd.Timedelta(days=MAX_AGE - 1), snapshot, freq="D")
    return pd.DataFrame({"truth": truth.reindex(index, fill_value=0), "observed": observed.reindex(index, fill_value=0)})


def report(frame: pd.DataFrame, curve: pd.Series, snapshot: pd.Timestamp) -> None:
    daily = series_by_day(frame, snapshot)
    age = (snapshot - daily.index).days
    daily["survival"] = curve.reindex(age).to_numpy()
    daily["corrected"] = daily.observed / daily.survival.clip(lower=0.02)
    weekly = daily.resample("W").sum()
    weekly = weekly[weekly.truth > 0]
    for label, column in (("наблюдаемое (как сейчас)", "observed"), ("с поправкой", "corrected")):
        error = (weekly[column] - weekly.truth).abs().sum() / weekly.truth.sum()
        print(f"  {label:26s} WAPE недельных сумм {error:.3f}")
    print("\n  возраст (дней): доля открытых, во сколько раз занижен день")
    for a in (7, 28, 60, 90, 180, 300):
        print(f"    {a:3d}: S = {curve[a]:.3f}  ×{1 / curve[a]:.1f}")
    tail = daily.tail(210)
    print("\n  примеры недель (факт / наблюдаемое / с поправкой):")
    sample = tail.resample("MS").sum()
    for period, row in sample.iterrows():
        print(f"    {period:%Y-%m}: {row.truth:8.0f} {row.observed:8.0f} {row.corrected:9.0f}")


if __name__ == "__main__":
    data = vacancies(sys.argv[1])
    data["created"] = pd.to_datetime(data.created)
    data["inactivated"] = pd.to_datetime(data.inactivated)
    print(f"вакансий {len(data):,}; срез {SNAPSHOT.date()}")
    curve = survival(data, SNAPSHOT)
    report(data, curve, SNAPSHOT)
    curve.to_csv(Path(sys.argv[1]).parent / "inid_survival_curve.csv", header=["survival"], index_label="age_days")
