"""Витрины, происхождение данных и отмена загрузки, после smoke_1pk и smoke_trudvsem.
python tests/smoke_marts.py http://127.0.0.1:8000
"""
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


def login(user, password):
    client = httpx.Client(base_url=BASE, headers=H, timeout=120)
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


def table(client, name, **params):
    r = client.get(f"/api/data/tables/{name}", params={"limit": 1000, **params})
    return r.json()["rows"] if r.status_code == 200 else None


eng, ana, met = login("eng", "Engineer123"), login("ana", "Analyst123"), login("met", "Methodist123")

runs = eng.get("/api/etl/runs", params={"limit": 50}).json()
last_ok = next(r for r in runs if r["status"] in ("success", "partial"))
# «Загрузка завершена» пишется после проверок и пересчёта витрин
deadline = time.time() + 300
while True:
    log = eng.get(f"/api/etl/runs/{last_ok['id']}").json()["log"]
    if any("Загрузка завершена" in l["message"] for l in log) or time.time() > deadline:
        break
    time.sleep(2)
check("после загрузки витрины обновлены", any("Витрины обновлены" in l["message"] for l in log), str([l["message"] for l in log][-3:]))

marts = {f"{t['schema']}.{t['name']}" for t in ana.get("/api/data/tables").json()}
check("аналитик видит витрины и происхождение", {"mart.vacancy_daily", "mart.alignment_index", "meta.lineage_nodes"} <= marts, str(marts))

daily = table(ana, "mart.vacancy_daily")
check("mart.vacancy_daily заполнена", daily and all(r["new_dpo_vacancies"] <= r["new_vacancies"] for r in daily), str(len(daily or [])))
check("в целевом ряду есть ДПО-вакансии", sum(r["new_dpo_vacancies"] for r in daily) > 0)

training = table(ana, "mart.training_okved", filter_column="territory_code", filter_value="RU")
years = {r["year"] for r in training or []}
check("mart.training_okved: РФ, 21 раздел × ПК/ПП за каждый год", training and len(training) == 42 * len(years), str(len(training or [])))
okved = table(ana, "mart.dim_okved")
check("mart.dim_okved: 21 раздел A–U", okved and len(okved) == 21 and {r["okved_section"] for r in okved} == set("ABCDEFGHIJKLMNOPQRSTU"))

index = {r["territory_code"]: r for r in table(ana, "mart.alignment_index")}
ru = index.get("RU")
check("индекс несоответствия по РФ рассчитан", ru and ru["mismatch_index"] is not None and 0 <= float(ru["mismatch_index"]) <= 1, str(ru))
shares = table(ana, "mart.alignment_okved", filter_column="territory_code", filter_value="RU")
share_sum = sum(float(r["training_share"] or 0) for r in shares if r["territory_code"] == "RU")
check("доли обучения по РФ в сумме 1", abs(share_sum - 1) < 1e-6, str(share_sum))
print(f"     индекс несоответствия РФ: {ru and ru['mismatch_index']}, ДПО-вакансий в расчёте: {ru and ru['dpo_vacancies_total']}")

rates = table(ana, "mart.key_rate_daily", order_by="day", desc="true", limit=1)
today = datetime.now(timezone(timedelta(hours=3))).date().isoformat()  # витрины живут по московскому времени
check("ставка протянута до сегодняшнего дня", rates and rates[0]["day"] >= today, str(rates))
health = {r["source_code"]: r for r in table(ana, "mart.source_health")}
check("состояние источников по всем трём", {"cbr_key_rate", "minobr_1pk", "trudvsem_vacancies"} <= set(health))
check("свежесть данных рассчитана", health["cbr_key_rate"]["hours_since_success"] is not None)

nodes = table(ana, "meta.lineage_nodes")
edges = table(ana, "meta.lineage_edges")
graph = {}
for e in edges:
    graph.setdefault(e["to_code"], []).append(e["from_code"])


def upstream(code):
    seen, stack = set(), [code]
    while stack:
        for parent in graph.get(stack.pop(), []):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


check("происхождение показателя прослеживается до источника",
      {"src.trudvsem", "raw.trudvsem_files", "stg.trudvsem_vacancies", "core.vacancies", "mart.vacancy_daily"} <= upstream("dash.subject")
      and "src.minobr_1pk" in upstream("ind.mismatch_index"), str(upstream("dash.subject")))
check("все связи ссылаются на существующие узлы", {e["from_code"] for e in edges} | {e["to_code"] for e in edges} <= {n["code"] for n in nodes})
check("методист не читает витрины", met.get("/api/data/tables").status_code == 403)

before = next(s for s in eng.get("/api/etl/sources").json() if s["code"] == "trudvsem_vacancies")["watermark"]
run_id = eng.post("/api/etl/sources/trudvsem_vacancies/runs", json={"params": {}}).json()["run_id"]
time.sleep(4)
check("методист не может отменить запуск", met.post(f"/api/etl/runs/{run_id}/cancel").status_code == 403)
check("инженер отменяет запуск", eng.post(f"/api/etl/runs/{run_id}/cancel").status_code == 200)
deadline = time.time() + 120
while time.time() < deadline:
    run = eng.get(f"/api/etl/runs/{run_id}").json()
    if any("отменена" in l["message"].lower() for l in run["log"]) or run["status"] not in ("running", "queued", "cancelled"):
        break
    time.sleep(2)
check("статус «отменена»", run["status"] == "cancelled" and run["finished_at"], str({k: run[k] for k in ("status", "error_message")}))
check("загрузчик остановился", any("отменена" in l["message"].lower() for l in run["log"]), str([l["message"] for l in run["log"]][-3:]))
after = next(s for s in eng.get("/api/etl/sources").json() if s["code"] == "trudvsem_vacancies")["watermark"]
check("отменённая загрузка не сдвинула метку", after == before, f"{before} → {after}")
check("повторная отмена завершённого запуска отклонена", eng.post(f"/api/etl/runs/{run_id}/cancel").status_code == 409)
check("после отмены можно запустить снова", eng.post("/api/etl/sources/cbr_key_rate/runs", json={}).status_code == 202)

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
