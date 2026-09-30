"""Признаки календаря и ключевой ставки.
Календарь публикуется заранее, поэтому его признаки для будущих дат утечкой не являются.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

CALENDAR_COLUMNS = ["is_workday", "is_shortened", "after_break", "break_len", "dow", "is_official"]
SARIMAX_EXOG = ["is_workday", "is_shortened", "after_break"]


def calendar_frame(rows: list[dict], start: date, end: date) -> pd.DataFrame:
    """Признаки календаря на все дни от start до end."""
    index = pd.date_range(start, end, freq="D")
    known = {pd.Timestamp(r["day"]): r for r in rows}
    records = []
    for ts in index:
        row = known.get(ts)
        if row is None:
            records.append({"is_workday": int(ts.weekday() < 5), "is_shortened": 0, "is_official": 0})
        else:
            records.append({"is_workday": int(row["is_workday"]), "is_shortened": int(row["day_type"] == "shortened"),
                            "is_official": 1})
    frame = pd.DataFrame(records, index=index)
    off = 1 - frame["is_workday"]
    # длина отрезка нерабочих дней, закончившегося накануне
    run = off.groupby((off == 0).cumsum()).cumsum()
    previous_run = run.shift(1).fillna(0)
    frame["after_break"] = ((frame["is_workday"] == 1) & (previous_run >= 1)).astype(int)
    frame["break_len"] = np.where(frame["after_break"] == 1, previous_run, 0).astype(int)
    frame["dow"] = index.weekday
    return frame[CALENDAR_COLUMNS]


def daily_key_rate(rows: list[dict], start: date, end: date) -> pd.Series:
    """Ставка по календарным дням."""
    index = pd.date_range(start, end, freq="D")
    if not rows:
        return pd.Series(np.nan, index=index)
    series = pd.Series({pd.Timestamp(r["day"]): float(r["rate"]) for r in rows}).sort_index()
    return series.reindex(series.index.union(index)).ffill().reindex(index)
