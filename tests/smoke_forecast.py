"""Производственный календарь и прогноз, после остальных сквозных проверок, нужна сеть.
python tests/smoke_forecast.py http://127.0.0.1:8000
"""
import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


def login(user, password):
    client = httpx.Client(base_url=BASE, headers=H, timeout=300, transport=httpx.HTTPTransport(retries=3))
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


eng, ana, met = login("eng", "Engineer123"), login("ana", "Analyst123"), login("met", "Methodist123")

run_id = eng.post("/api/etl/sources/prod_calendar/runs", json={"params": {"years": [2025, 2026]}}).json()["run_id"]
deadline = time.time() + 300
while time.time() < deadline:
    run = eng.get(f"/api/etl/runs/{run_id}").json()
    if run["status"] not in ("queued", "running") and any(l["message"].startswith("Загрузка завершена") for l in run["log"]):
        break
    time.sleep(2)
check("календарь 2025–2026 загружен", run["status"] == "success" and run["records_received"] == 730, str({k: run[k] for k in ("status", "records_received", "error_message")}))
days = {r["day"]: r for r in eng.get("/api/data/tables/core.calendar_days", params={"filter_column": "day", "filter_value": "2026-0", "limit": 1000}).json()["rows"]}
check("праздник, перенос и сокращённый день", days["2026-05-11"]["day_type"] == "holiday" and days["2026-05-11"]["transferred_from"] == "2026-05-09"
      and days["2026-04-30"]["day_type"] == "shortened" and days["2026-09-19"]["day_type"] == "weekend", str(days.get("2026-05-11")))
again = eng.post("/api/etl/sources/prod_calendar/runs", json={"params": {"years": [2026]}}).json()["run_id"]
time.sleep(8)
run = eng.get(f"/api/etl/runs/{again}").json()
check("повторная загрузка календаря идемпотентна", run["records_inserted"] == 0 and run["records_updated"] == 0, str(run))

check("аналитик не запускает расчёт прогноза", ana.post("/api/forecast/runs").status_code == 403)
check("методисту прогноз недоступен", met.get("/api/forecast/latest").status_code == 403)
models = ana.get("/api/forecast/latest").json()["models"]
check("модели обоих контуров в справочнике",
      {"seasonal_naive", "sarimax", "gbm", "naive", "ets", "sarimax_m", "blend"} == {m["code"] for m in models}
      and {m["code"] for m in models if m["role"] == "baseline"} == {"seasonal_naive", "naive"},
      str([(m["code"], m["role"]) for m in models]))

before = len(eng.get("/api/forecast/runs").json())
check("инженер запускает расчёт", eng.post("/api/forecast/runs").status_code == 202)
time.sleep(0.5)
check("второй одновременный расчёт отклонён", eng.post("/api/forecast/runs").status_code == 409)
deadline = time.time() + 900
while time.time() < deadline:
    runs = eng.get("/api/forecast/runs").json()
    if len(runs) > before and runs[0]["status"] != "running":
        break
    time.sleep(3)
fr = runs[0]
print(f"     расчёт: {fr['status']}, {round(fr['duration_sec'])} с, рядов {fr['series_count']}; {fr['message']}")
check("расчёт завершён без ошибки", fr["status"] in ("success", "insufficient_data"), str(fr))

latest = ana.get("/api/forecast/latest").json()
if fr["status"] == "success":
    run = latest["run"]
    forecast = latest["forecast"]
    check("прогноз на горизонт по всем моделям", len(forecast) == 3 * run["horizon_days"], str(len(forecast)))
    check("прогноз неотрицателен, интервал упорядочен", all(float(v["yhat"]) >= 0 and float(v["yhat_lower"]) <= float(v["yhat_upper"]) for v in forecast))
    check("одна выбранная модель на ряд", len({v["model_code"] for v in forecast if v["is_selected"]}) == 1)
    check("прогноз начинается со дня после последнего фактического", min(v["day"] for v in forecast) > run["last_actual_day"])
    buckets = {(m["territory_code"], m["model_code"], m["horizon_bucket"]) for m in latest["metrics"]}
    check("метрики по моделям и корзинам горизонта", all(("ALL", m, b) in buckets for m in ("seasonal_naive", "sarimax", "gbm")
                                                        for b in ("1-7", "8-14", "15-21", "22-28", "all")))
    bt = latest["backtest"]
    check("проверка на истории: прогноз только после точки отсчёта", bt and all(b["day"] > b["origin_day"] for b in bt))
    check("базовая модель — ноль в сравнении с собой", all(m["skill_vs_baseline"] in (None, 0, "0", "0.000000") or abs(float(m["skill_vs_baseline"])) < 1e-9
                                                           for m in latest["metrics"] if m["model_code"] == "seasonal_naive"))
else:
    check("при нехватке данных понятное сообщение", "Недостаточно" in (fr["message"] or "") or "нет ни одной" in (fr["message"] or ""), fr["message"])

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
