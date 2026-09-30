"""Эксперимент. Прогнозируемость рядов безработицы Росстата по субъектам."""
import re
import sys
import warnings
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.statespace.sarimax import SARIMAX

warnings.filterwarnings("ignore")
HERE = Path(__file__).parent
MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "май": 5, "мая": 5, "июн": 6, "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}


def last_month(label: str) -> pd.Timestamp | None:
    text = str(label).lower().replace("\n", " ")
    year = re.findall(r"(20\d\d)", text)
    parts = text.split("-")
    tail = parts[-1]
    month = next((m for k, m in MONTHS.items() if k in tail), None)
    return pd.Timestamp(int(year[-1][:4]), month, 1) if year and month else None


def load(file: str, sheet: str) -> pd.DataFrame:
    ws = openpyxl.load_workbook(HERE / file, read_only=True, data_only=True)[sheet]
    rows = list(ws.iter_rows(values_only=True))
    header = rows[4]
    dates = [last_month(h) for h in header]
    data = {}
    for row in rows[5:]:
        name = row[0]
        if not name or not isinstance(name, str):
            continue
        values = {d: float(v) for d, v in zip(dates, row) if d is not None and isinstance(v, (int, float))}
        if len(values) > 60:
            data[name.strip()] = pd.Series(values)
    return pd.DataFrame(data).sort_index().asfreq("MS")


def forecast(model: str, y: pd.Series, h: int) -> np.ndarray:
    if model == "naive":
        return np.repeat(y.iloc[-1], h)
    if model == "seasonal_naive":
        return y.iloc[-12:-12 + h].to_numpy() if h < 12 else y.iloc[-12:].to_numpy()[:h]
    try:
        if model == "sarimax":
            fit = SARIMAX(np.log(y), order=(1, 1, 0), seasonal_order=(0, 1, 1, 12)).fit(disp=False)
            return np.exp(fit.forecast(h))
        if model == "ets":
            fit = ExponentialSmoothing(np.log(y), trend="add", damped_trend=True, seasonal="add", seasonal_periods=12).fit()
            return np.exp(fit.forecast(h))
    except Exception:  # noqa: BLE001
        return np.repeat(y.iloc[-1], h)


def run(frame: pd.DataFrame, horizon: int, origins: int, label: str) -> None:
    frame = frame.dropna(axis=1)
    models = ["naive", "seasonal_naive", "sarimax", "ets"]
    errors = {m: [] for m in models}
    actual_sum = 0.0
    last = len(frame) - horizon
    for o in range(last - origins + 1, last + 1):
        for col in frame.columns:
            y = frame[col].iloc[:o]
            truth = frame[col].iloc[o:o + horizon].to_numpy()
            actual_sum += truth[-1]
            for m in models:
                errors[m].append((abs(forecast(m, y, horizon)[-1] - truth[-1]), abs(forecast(m, y, horizon)[-1] - truth[-1]) / truth[-1]))
    base = sum(e for e, _ in errors["naive"])
    print(f"\n{label}: рядов {frame.shape[1]}, месяцев {frame.shape[0]}, точек отсчёта {origins}, горизонт {horizon} мес. (оценка на последнем месяце горизонта)")
    for m in models:
        abs_sum = sum(e for e, _ in errors[m])
        print(f"  {m:15s} WAPE {abs_sum / actual_sum:.3f}  MAPE {np.mean([p for _, p in errors[m]]):.3f}  против наивной {1 - abs_sum / base:+.1%}")


if __name__ == "__main__":
    unemployed = load("trud_3_15-72.xlsx", "3")
    print(unemployed.index.min(), unemployed.index.max(), unemployed.shape)
    ru = unemployed[["Российская Федерация"]]
    regions = unemployed.drop(columns=[c for c in unemployed.columns if "федеральн" in c.lower() or c == "Российская Федерация"])
    sample = regions.iloc[:, : int(sys.argv[1]) if len(sys.argv) > 1 else 20]
    for h in (3, 6):
        run(ru, h, 24, "РФ, безработные")
        run(sample, h, 12, "Субъекты, безработные")
