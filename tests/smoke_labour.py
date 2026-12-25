"""Росстат и месячный прогноз, после smoke_forecast, нужна сеть.
python tests/smoke_labour.py http://127.0.0.1:8000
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
    client = httpx.Client(base_url=BASE, headers=H, timeout=600, transport=httpx.HTTPTransport(retries=3))
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


eng, ana, met = login("eng", "Engineer123"), login("ana", "Analyst123"), login("met", "Methodist123")

targets = ana.get("/api/forecast/latest").json()["targets"]
check("цели прогноза: вакансии и два показателя рынка труда",
      {t["code"] for t in targets} == {"new_dpo_vacancies", "unemployed_3m", "unemployment_rate_3m"}, str(targets))
check("неизвестная цель отклоняется", ana.get("/api/forecast/latest", params={"target": "нет"}).status_code == 404)

runs_before = len(eng.get("/api/forecast/runs").json())
run_id = eng.post("/api/etl/sources/rosstat_labour/runs", json={"params": {"force": True}}).json()["run_id"]
deadline = time.time() + 1800
while time.time() < deadline:
    run = eng.get(f"/api/etl/runs/{run_id}").json()
    if run["status"] not in ("queued", "running") and any(l["message"].startswith("Загрузка завершена") for l in run["log"]):
        break
    time.sleep(5)
print(f"     загрузка: {run['status']}, получено {run['records_received']}, отклонено {run['records_rejected']}")
check("книги Росстата загружены", run["status"] in ("success", "partial") and run["records_received"] > 40000,
      str({k: run[k] for k in ("status", "records_received", "error_message")}))
check("сертификат ведомственного центра принят", "сертификат" not in (run["error_message"] or ""), run["error_message"] or "")

engineer_tables = {f"{t['schema']}.{t['name']}": t for t in eng.get("/api/data/tables").json()}
check("значения показателей доступны инженеру", engineer_tables.get("core.labour_values", {}).get("estimated_rows", 0) > 30000,
      str(engineer_tables.get("core.labour_values")))
rows = ana.get("/api/data/tables/mart.labour_monthly", params={"limit": 5}).json()
check("витрина рынка труда доступна аналитику", len(rows["rows"]) == 5 and rows["has_more"], str(rows.get("has_more")))
check("аналитику доступны только витрины, ядро — нет",
      eng.get("/api/data/tables/core.labour_values", params={"limit": 1}).status_code == 200
      and ana.get("/api/data/tables/core.labour_values", params={"limit": 1}).status_code == 404
      and met.get("/api/data/tables/core.labour_values", params={"limit": 1}).status_code == 403)

deadline = time.time() + 1200
while time.time() < deadline:
    runs = eng.get("/api/forecast/runs").json()
    if len(runs) >= runs_before + 2 and all(r["status"] != "running" for r in runs[:2]):
        break
    time.sleep(5)
labour_runs = [r for r in runs if r["target"] in ("unemployed_3m", "unemployment_rate_3m")][:2]
check("после загрузки рассчитаны оба показателя", len(labour_runs) == 2 and all(r["status"] == "success" for r in labour_runs),
      str([(r["target"], r["status"], r["message"]) for r in labour_runs]))
check("месячная частота и горизонт", all(r["frequency"] == "month" and r["horizon_days"] == 6 for r in labour_runs),
      str([(r["frequency"], r["horizon_days"]) for r in labour_runs]))

latest = ana.get("/api/forecast/latest", params={"target": "unemployed_3m", "history_days": 1200}).json()
run = latest["run"]
models = {v["model_code"] for v in latest["forecast"]}
check("прогноз по всем моделям контура", models == {"naive", "seasonal_naive", "ets", "sarimax_m", "blend"}, str(models))
check("горизонт 6 месяцев на ряд", len(latest["forecast"]) == 5 * run["horizon_days"], str(len(latest["forecast"])))
check("прогноз начинается с месяца после последнего факта",
      min(v["day"] for v in latest["forecast"]) > run["last_actual_day"])
check("прогнозируются РФ и федеральные округа", len(latest["territories"]) == 9
      and {t["kind"] for t in latest["territories"]} == {"country", "federal_district"}, str(latest["territories"]))
check("базовая модель месячного контура — наивная", latest["baseline_model"] == "naive")

buckets = {(m["territory_code"], m["model_code"], m["horizon_bucket"]) for m in latest["metrics"]}
check("метрики по корзинам горизонта", all(("ALL", m, b) in buckets for m in ("naive", "ets", "blend")
                                           for b in ("1-3", "4-6", "all")), str(sorted(b for _, _, b in buckets)))
selected = [m for m in latest["metrics"] if m["territory_code"] == "ALL" and m["horizon_bucket"] == "all"
            and m["model_code"] == run["selected_model"]][0]
baseline = [m for m in latest["metrics"] if m["territory_code"] == "ALL" and m["horizon_bucket"] == "all"
            and m["model_code"] == "naive"][0]
print(f"     {run['selected_model']}: WAPE {float(selected['wape']):.3f} против наивной {float(baseline['wape']):.3f}")
check("выбранная модель не хуже наивной", float(selected["wape"]) <= float(baseline["wape"]),
      f"{selected['wape']} против {baseline['wape']}")
check("выигрыш против базовой рассчитан", selected["skill_vs_baseline"] is not None and float(selected["skill_vs_baseline"]) >= 0)
check("интервал упорядочен и неотрицателен",
      all(float(v["yhat_lower"]) <= float(v["yhat"]) <= float(v["yhat_upper"]) and float(v["yhat_lower"]) >= 0
          for v in latest["forecast"] if v["is_selected"]))
check("проверка на истории: прогноз только после точки отсчёта",
      latest["backtest"] and all(b["day"] > b["origin_day"] for b in latest["backtest"]))

shown = ana.get("/api/forecast/latest", params={"target": "unemployed_3m"}).json()
first_origin = min(b["origin_day"] for b in shown["backtest"])
check("на графике три года истории и два года до первой точки проверки",
      len(shown["actual"]) >= 36 and sum(a["day"] <= first_origin for a in shown["actual"]) >= 24,
      f"месяцев {len(shown['actual'])}, первая точка {first_origin}, история с {shown['actual'][0]['day']}")

vac = ana.get("/api/forecast/latest").json()
week = [m for m in vac["metrics"] if m["horizon_bucket"] == "week"]
check("метрики недельных сумм рассчитаны", len(week) >= 3 and all(m["wape"] is not None for m in week), str(week))
check("у базовой модели выигрыш против себя нулевой",
      all(abs(float(m["skill_vs_baseline"])) < 1e-9 for m in week if m["model_code"] == vac["baseline_model"]))
daily_all = [m for m in vac["metrics"] if m["territory_code"] == "ALL" and m["horizon_bucket"] == "all"
             and m["model_code"] == vac["selected_model"]][0]
week_all = [m for m in week if m["territory_code"] == "ALL" and m["model_code"] == vac["selected_model"]][0]
check("недельная ошибка меньше суточной", float(week_all["wape"]) < float(daily_all["wape"]),
      f"{week_all['wape']} против {daily_all['wape']}")

check("аналитик не запускает расчёт", ana.post("/api/forecast/runs?target=unemployed_3m").status_code == 403)
check("методисту прогноз недоступен", met.get("/api/forecast/latest", params={"target": "unemployed_3m"}).status_code == 403)
check("запуск с неизвестной целью отклонён", eng.post("/api/forecast/runs?target=нет").status_code == 404)

subject = ana.get("/api/dashboards/subject").json()
labour = subject.get("labour", {})
check("на предметном дашборде есть показатель рынка труда",
      labour.get("latest") and labour["latest"]["indicator_code"] == "unemployment_rate_3m", str(labour))
check("в карточке рынка труда есть прогноз", labour.get("forecast") and labour["forecast"]["yhat"] is not None, str(labour))

lineage = ana.get("/api/dashboards/lineage").json()
codes = {n["code"] for n in lineage["nodes"]}
check("источник Росстата в реестре происхождения",
      {"src.rosstat", "core.labour_values", "mart.labour_monthly", "ind.unemployment"} <= codes)

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
