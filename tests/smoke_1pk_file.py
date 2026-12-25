"""Свод 1-ПК из файла («Скачать вручную»), после smoke_api и smoke_etl. Сеть не нужна.
python tests/smoke_1pk_file.py http://127.0.0.1:8000 "<папка>/Своды 1-ПК 2025.zip"
"""
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
FILE = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("Своды 1-ПК 2025.zip")
YEAR = 2025
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


def upload(client, year, name, content):
    return client.post("/api/etl/sources/minobr_1pk/upload", params={"year": year, "name": name}, content=content,
                       headers={"Content-Type": "application/octet-stream"})


def wait(client, run_id, timeout=900):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/api/etl/runs/{run_id}").json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(3)
    return data


content = FILE.read_bytes()
eng = httpx.Client(base_url=BASE, headers=H, timeout=120)
check("вход инженера", eng.post("/api/auth/login", json={"login": "eng", "password": "Engineer123"}).status_code == 200)

# Отказы до постановки в очередь
r = upload(eng, YEAR, "svod.xlsx", content)
check("формат не того года отклонён", r.status_code == 422 and "архив zip" in r.json()["detail"], r.text)
r = upload(eng, YEAR, "svod.zip", "<html>Ведутся технические работы</html>".encode("utf-8"))
check("страница сайта вместо архива отклонена", r.status_code == 422 and "не является" in r.json()["detail"], r.text)
r = upload(eng, 2024, FILE.name, content)
check("свод другого года отклонён по заголовку книги", r.status_code == 422 and "за 2025 год" in r.json()["detail"], r.text)
r = upload(eng, 2010, FILE.name, content)
check("год до 2014 отклонён", r.status_code == 422, r.text)
r = eng.post("/api/etl/sources/minobr_1pk/runs", json={"params": {"years": [YEAR], "upload": "../../secrets.json"}})
check("путь к файлу за пределами папки загрузок не принят", r.status_code == 422, r.text)

analyst = httpx.Client(base_url=BASE, headers=H, timeout=60)
if analyst.post("/api/auth/login", json={"login": "analyst1", "password": "Analyst123"}).status_code == 200:
    check("аналитику загрузка свода запрещена", upload(analyst, YEAR, FILE.name, content).status_code == 403)

# Загрузка
started = time.time()
r = upload(eng, YEAR, FILE.name, content)
check("файл принят, загрузка в очереди", r.status_code == 202 and r.json()["year_checked"], r.text)
run = wait(eng, r.json()["run_id"])
log = "\n".join(l["message"] for l in run["log"])
print(f"     загрузка из файла: {round(time.time() - started)} с; получено {run['records_received']}, "
      f"добавлено {run['records_inserted']}, отклонено {run['records_rejected']}")
check("загрузка из файла успешна", run["status"] == "success", f"{run['status']}: {run['error_message']}\n{log[-1200:]}")
check("в журнале – свод из файла", "загружен вручную" in log and "из файла" in run["source_name"], run["source_name"])
check("все книги загружены", "загружено книг 94 из 94" in log, log[-600:])
check("значения загружены", run["records_inserted"] > 200_000, str(run["records_inserted"]))
check("метка – год свода", run["watermark_after"] == str(YEAR), str(run["watermark_after"]))
check("запуск вручную от инженера", run["trigger_type"] == "manual" and run["requested_by"] == "eng",
      f"{run['trigger_type']} {run['requested_by']}")

r = upload(eng, YEAR, FILE.name, content)
again = wait(eng, r.json()["run_id"])
log2 = "\n".join(l["message"] for l in again["log"])
check("тот же файл повторно – без дублей", again["status"] == "success" and again["records_inserted"] == 0
      and "не изменился" in log2, log2[-400:])

years = eng.get("/api/etl/sources/minobr_1pk/years").json()
check("свод виден в годах на вкладке «Источники»", YEAR in [y["year"] for y in years["loaded"]])
admin = httpx.Client(base_url=BASE, headers=H, timeout=60)
if admin.post("/api/auth/login", json={"login": "chief", "password": "Admin12345"}).status_code == 200:
    audit = admin.get("/api/admin/audit").json()["rows"]
    items = audit["items"] if isinstance(audit, dict) else audit
    check("загрузка из файла записана в журнал аудита",
          any(a.get("action") == "run.started" and "upload" in str(a.get("details")) for a in items))

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
