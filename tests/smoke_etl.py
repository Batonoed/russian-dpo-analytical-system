"""Конвейер, после smoke_api, нужна сеть.
python tests/smoke_etl.py http://127.0.0.1:8000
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


def wait_run(client, run_id, timeout=300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/etl/runs/{run_id}").json()
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(2)
    return run


admin = httpx.Client(base_url=BASE, headers=H, timeout=30)
check("вход администратора", admin.post("/api/auth/login", json={"login": "chief", "password": "Admin12345"}).status_code == 200)
admin.post("/api/admin/users", json={"login": "eng", "password": "Engineer123", "role": "engineer"})
admin.post("/api/admin/users", json={"login": "met", "password": "Methodist123", "role": "methodist"})

eng = httpx.Client(base_url=BASE, headers=H, timeout=30)
met = httpx.Client(base_url=BASE, headers=H, timeout=30)
check("вход инженера", eng.post("/api/auth/login", json={"login": "eng", "password": "Engineer123"}).status_code == 200)
check("вход методиста", met.post("/api/auth/login", json={"login": "met", "password": "Methodist123"}).status_code == 200)

sources = eng.get("/api/etl/sources").json()
cbr = next((s for s in sources if s["code"] == "cbr_key_rate"), None)
check("источник зарегистрирован", cbr is not None and cbr["implemented"], str(sources))
check("расписание по умолчанию и следующий запуск", cbr["schedule_cron"] == "30 16 * * 1-5" and cbr["next_run_at"], str(cbr))
check("методисту запуск недоступен", met.post("/api/etl/sources/cbr_key_rate/runs", json={}).status_code == 403)
check("администратору конвейер недоступен", admin.get("/api/etl/sources").status_code == 403)
check("неверный cron отклонён", eng.patch("/api/etl/sources/cbr_key_rate", json={"schedule_cron": "каждый день"}).status_code == 422)

r = eng.post("/api/etl/sources/cbr_key_rate/runs", json={})
check("первая загрузка поставлена в очередь", r.status_code == 202, r.text)
run_id = r.json()["run_id"]
check("повторный запуск во время выполнения отклонён", eng.post("/api/etl/sources/cbr_key_rate/runs", json={}).status_code == 409)
run1 = wait_run(eng, run_id)
check("первая загрузка успешна", run1["status"] == "success", str({k: run1[k] for k in ("status", "error_message")}))
check("данные загружены", run1["records_inserted"] > 2500, f"inserted={run1['records_inserted']}")
check("метка установлена", run1["watermark_after"] and run1["watermark_after"] >= "2026-09-01", str(run1["watermark_after"]))
check("журнал запуска заполнен", len(run1["log"]) >= 5)
print("     первая загрузка:", run1["records_received"], "получено,", run1["records_inserted"], "добавлено,",
      round(run1["duration_sec"], 1), "с")

run2 = wait_run(eng, eng.post("/api/etl/sources/cbr_key_rate/runs", json={}).json()["run_id"])
check("повторная загрузка успешна", run2["status"] == "success", str(run2["error_message"]))
check("инкрементальность: запрошен только хвост периода", run2["records_received"] < 60, f"received={run2['records_received']}")
check("идемпотентность: ничего не добавлено и не изменено",
      run2["records_inserted"] == 0 and run2["records_updated"] == 0, str(run2))

run3 = wait_run(eng, eng.post("/api/etl/sources/cbr_key_rate/runs",
                              json={"params": {"date_from": "2024-01-01", "date_to": "2024-12-31"}}).json()["run_id"])
check("перезагрузка периода не создаёт дублей", run3["status"] == "success" and run3["records_inserted"] == 0
      and run3["records_unchanged"] > 200, str(run3))
check("перезагрузка периода не сдвигает метку", run3["watermark_after"] == run2["watermark_after"])

check("отключение источника", eng.patch("/api/etl/sources/cbr_key_rate", json={"is_enabled": False}).status_code == 200)
src = next(s for s in eng.get("/api/etl/sources").json() if s["code"] == "cbr_key_rate")
check("отключённый источник снят с расписания", src["next_run_at"] is None)
eng.patch("/api/etl/sources/cbr_key_rate", json={"is_enabled": True})

runs = eng.get("/api/etl/runs?source=cbr_key_rate").json()
check("журнал загрузок", len(runs) == 3 and runs[0]["requested_by"] == "eng")
check("логи загрузчиков доступны", eng.get("/api/etl/logs?level=INFO").status_code == 200)
check("системный журнал доступен", len(eng.get("/api/etl/system-log").json()["lines"]) > 0)
audit = admin.get("/api/admin/audit").json()["rows"]
check("запуски попадают в аудит", any(a["action"] == "run.started" for a in audit))

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
