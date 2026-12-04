"""Модели прогноза. predict получает ряды, уже обрезанные по origin, и возвращает прогноз на horizon дней."""
from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd

from dpo_monitor.forecast.features import CALENDAR_COLUMNS, SARIMAX_EXOG


@dataclass
class Context:
    calendar: pd.DataFrame
    key_rate: pd.Series


def future_index(origin: pd.Timestamp, horizon: int) -> pd.DatetimeIndex:
    return pd.date_range(origin + pd.Timedelta(days=1), periods=horizon, freq="D")


class SeasonalNaive:
    code = "seasonal_naive"

    def __init__(self, window_days: int = 28) -> None:
        self.window_days = window_days

    def predict(self, history: dict[str, pd.Series], origin: pd.Timestamp, horizon: int, context: Context) -> dict[str, np.ndarray]:
        result = {}
        for name, y in history.items():
            last_week = y.iloc[-7:].to_numpy(dtype=float)
            result[name] = np.array([last_week[(h - 1) % 7] for h in range(1, horizon + 1)])
        return result


class Sarimax:
    code = "sarimax"

    def __init__(self, window_days: int = 84) -> None:
        self.window_days = window_days

    def predict(self, history, origin, horizon, context):
        from statsmodels.tsa.statespace.sarimax import SARIMAX

        future = future_index(origin, horizon)
        exog_future = context.calendar.loc[future, SARIMAX_EXOG].to_numpy(dtype=float)
        result = {}
        for name, y in history.items():
            train = y.iloc[-self.window_days:]
            exog = context.calendar.loc[train.index, SARIMAX_EXOG].to_numpy(dtype=float)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    model = SARIMAX(train.to_numpy(dtype=float), exog=exog, order=(1, 0, 1), seasonal_order=(1, 0, 1, 7),
                                    trend="c", enforce_stationarity=False, enforce_invertibility=False)
                    fitted = model.fit(disp=False, maxiter=200)
                    forecast = fitted.forecast(horizon, exog=exog_future)
                if not np.all(np.isfinite(forecast)):
                    raise ValueError("нечисловой прогноз")
                # Оптимизация на разреженном ряду может разойтись
                if np.max(np.abs(forecast)) > max(3 * float(train.max()), 10.0):
                    raise ValueError("прогноз вне правдоподобного диапазона")
            except Exception:  # noqa: BLE001 – запасной вариант сезонная наивная
                last_week = y.iloc[-7:].to_numpy(dtype=float)
                forecast = np.array([last_week[(h - 1) % 7] for h in range(1, horizon + 1)])
            result[name] = np.clip(np.asarray(forecast, dtype=float), 0, None)
        return result


class GradientBoosting:
    """Общая модель для всех рядов с прямым многошаговым прогнозом.

    Строка обучения – ряд, точка отсчёта a и горизонт h. Признаки берутся до a и по календарю дня a+h,
    цель нормируется на средний уровень ряда за 28 дней до a.

    Нормированная цель в обучении ограничивается сверху target_cap. Массовая публикация вакансий одним
    работодателем (Волгоградская область, 11–15.06.2026, до 655 ДПО-вакансий в день при обычных единицах)
    давала цель в сотни раз выше уровня ряда. Пуассоновские потери подстраивались под такие точки и завышали
    прогноз всех рядов в 1,5–2,5 раза (WAPE 0,961 против 0,389 с ограничением). В обычном ряду день
    не превышает 2,4 среднего за 28 дней, поэтому порог 3 срезает только аномалии.
    """

    code = "gbm"
    # Ключевая ставка в признаки не входит. На доступной истории она давала ложную связь
    # с ростом ряда из-за смещения выжившего (WAPE 0,554 со ставкой против 0,444 без неё)
    FEATURES = ["h", "mean7", "dow_mean28", "last_same_dow",
                "dow", "is_workday", "is_shortened", "after_break", "break_len"]

    def __init__(self, window_days: int = 140, random_state: int = 0, target_cap: float | None = 3.0) -> None:
        self.window_days = window_days
        self.random_state = random_state
        self.target_cap = target_cap

    def _rows(self, history, anchors, horizon, context, targets: bool) -> pd.DataFrame:
        records = []
        calendar = context.calendar[[c for c in CALENDAR_COLUMNS if c != "is_official"]].to_dict("index")
        for name, y in history.items():
            values = y.to_numpy(dtype=float)
            position = {ts: i for i, ts in enumerate(y.index)}
            last_index = y.index[-1]
            for anchor in anchors:
                i = position.get(anchor)
                if i is None or i < 27:
                    continue
                window28 = values[i - 27:i + 1]
                scale = max(window28.mean(), 0.5)
                mean7 = values[i - 6:i + 1].mean() / scale
                weekdays = y.index[i - 27:i + 1].weekday
                dow_mean = {d: window28[weekdays == d].mean() / scale for d in range(7)}
                rate = context.key_rate.get(anchor, np.nan)
                rate_28 = context.key_rate.get(anchor - pd.Timedelta(days=28), np.nan)
                for h in range(1, horizon + 1):
                    target_day = anchor + pd.Timedelta(days=h)
                    if targets and target_day > last_index:
                        break
                    back = (anchor.weekday() - target_day.weekday()) % 7
                    records.append({
                        "name": name, "day": target_day, "h": h, "scale": scale, "mean7": mean7,
                        "dow_mean28": dow_mean[target_day.weekday()], "last_same_dow": values[i - back] / scale,
                        "key_rate": rate, "key_rate_change28": rate - rate_28,
                        **calendar[target_day],
                        "y": values[position[target_day]] / scale if targets else np.nan,
                    })
        return pd.DataFrame.from_records(records)

    def predict(self, history, origin, horizon, context):
        from sklearn.ensemble import HistGradientBoostingRegressor

        anchors = pd.date_range(origin - pd.Timedelta(days=self.window_days - 1), origin - pd.Timedelta(days=1), freq="D")
        train = self._rows(history, anchors, horizon, context, targets=True)
        test = self._rows(history, [origin], horizon, context, targets=False)
        future = future_index(origin, horizon)
        if train.empty or test.empty or not np.isfinite(train["y"]).all() or train["y"].sum() <= 0:
            # не на чем обучать, запасной вариант сезонная наивная
            return SeasonalNaive().predict(history, origin, horizon, context)
        model = HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=40,
                                              loss="poisson", random_state=self.random_state)
        target = train["y"] if self.target_cap is None else train["y"].clip(upper=self.target_cap)
        model.fit(train[self.FEATURES], target)
        test["yhat"] = np.clip(model.predict(test[self.FEATURES]), 0, None) * test["scale"]
        result = {}
        for name in history:
            part = test[test["name"] == name].set_index("day")["yhat"].reindex(future)
            result[name] = part.fillna(0).to_numpy(dtype=float)
        return result


def build_models(windows: dict[str, int], gbm_target_cap: float | None = 3.0) -> list:
    return [SeasonalNaive(windows.get("seasonal_naive", 28)), Sarimax(windows.get("sarimax", 84)),
            GradientBoosting(windows.get("gbm", 140), target_cap=gbm_target_cap)]
