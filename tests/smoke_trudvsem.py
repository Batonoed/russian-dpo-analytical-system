"""Загрузчик «Работы России» и вкладка «Данные», после smoke_etl, нужна сеть.
python tests/smoke_trudvsem.py http://127.0.0.1:8000
"""
import gzip
import json
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


def run(client, params, timeout=900):
    r = client.post("/api/etl/sources/trudvsem_vacancies/runs", json={"params": params})
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/api/etl/runs/{run_id}").json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(2)
    return data


def vacancy(vid, modified, fetched, **extra):
    base = {"id": vid, "date_modify": modified, "creation-date": "2026-01-01", "_fetched_at": fetched,
            "region": {"region_code": "7700000000000", "name": "г Москва"}, "job-name": "Специалист",
            "requirements": "Опыт работы от 1 года", "duty": "Работа", "salary_min": 50000, "salary_max": 70000,
            "source": "Вакансия работодателя", "company": {"inn": "7718620740", "name": "ООО Ромашка", "email": "hr@romashka.ru"},
            "contact_person": "Иванова Анна", "contact_list": [{"contact_type": "Телефон", "contact_value": "+7 900 000-00-00"}]}
    base.update(extra)
    return base


def write(directory, name, rows):
    with gzip.open(directory / name, "wt", encoding="utf-8") as f:
        for row in rows:
            f.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + "\n")


def rows(client, table, column=None, value=None):
    q = {"limit": 100}
    if column:
        q.update(filter_column=column, filter_value=value)
    return client.get(f"/api/data/tables/{table}", params=q).json()["rows"]


eng = httpx.Client(base_url=BASE, headers=H, timeout=120)
admin = httpx.Client(base_url=BASE, headers=H, timeout=60)
check("вход инженера", eng.post("/api/auth/login", json={"login": "eng", "password": "Engineer123"}).status_code == 200)
admin.post("/api/auth/login", json={"login": "chief", "password": "Admin12345"})
admin.post("/api/admin/users", json={"login": "ana", "password": "Analyst123", "role": "analyst"})
ana = httpx.Client(base_url=BASE, headers=H, timeout=60)
check("вход аналитика", ana.post("/api/auth/login", json={"login": "ana", "password": "Analyst123"}).status_code == 200)

src = next((s for s in eng.get("/api/etl/sources").json() if s["code"] == "trudvsem_vacancies"), None)
check("источник зарегистрирован без расписания", src and src["implemented"] and src["schedule_cron"] is None)

fixture = Path(tempfile.mkdtemp(prefix="dpo_trudvsem_"))
day = fixture / "2026-01-01"
day.mkdir()
write(day, "20260101T000000Z_full.jsonl.gz", [
    vacancy("v1", "2026-01-01T10:00:00+0300", "2026-01-01T08:00:00Z",
            requirements="Наличие удостоверения о повышении квалификации по охране труда"),
    vacancy("v2", "2026-01-01T10:00:00+0300", "2026-01-01T08:00:00Z",
            company={"inn": "771234567890", "name": "ИП Петров Пётр Петрович"}),
    vacancy("v3", "2026-01-01T10:00:00+0300", "2026-01-01T08:00:00Z", region={"region_code": "0000000000000"}),
    vacancy("v4", "не дата", "2026-01-01T08:00:00Z"),
])
write(day, "20260102T000000Z_incremental.jsonl.gz", [
    vacancy("v1", "2026-01-02T12:00:00+0300", "2026-01-02T08:00:00Z", salary_min=60000,
            requirements="Наличие удостоверения о повышении квалификации по охране труда"),
    vacancy("v5", "2026-01-02T12:00:00+0300", "2026-01-02T08:00:00Z", requirements="Группа по электробезопасности не ниже III"),
])
write(day, "20260103T000000Z_full.jsonl.gz", [
    vacancy("v1", "2026-01-02T12:00:00+0300", "2026-01-03T08:00:00Z", salary_min=60000,
            requirements="Наличие удостоверения о повышении квалификации по охране труда"),
    vacancy("v5", "2026-01-02T12:00:00+0300", "2026-01-03T08:00:00Z", requirements="Группа по электробезопасности не ниже III"),
])

r1 = run(eng, {"import_dir": str(fixture)})
log1 = "\n".join(l["message"] for l in r1["log"])
check("импорт завершён (с отклонениями — битая дата)", r1["status"] == "partial" and r1["records_rejected"] == 1,
      f"{r1['status']} {r1['error_message']}\n{log1[-1500:]}")
check("импорт: новые вакансии и новая версия", r1["records_inserted"] == 4 and r1["records_updated"] == 1,
      str({k: r1[k] for k in ("records_received", "records_inserted", "records_updated", "records_unchanged")}))
check("неизвестный код региона в журнале", "0000000000000" in log1)

v = {row["vacancy_id"]: row for row in rows(eng, "core.vacancies")}
check("в ядре 4 вакансии", set(v) == {"v1", "v2", "v3", "v5"}, str(list(v)))
check("актуальная версия вакансии", v["v1"]["salary_min"] in (60000, "60000"), str(v.get("v1")))
check("признак ДПО определён", v["v1"]["requires_dpo"] and "повышение_квалификации" in v["v1"]["dpo_markers"]
      and not v["v1"]["requires_training"], str(v.get("v1")))
check("признак профобучения определён", v["v5"]["requires_training"] and v["v5"]["training_markers"] == ["группа_допуска"]
      and not v["v5"]["requires_dpo"], str(v.get("v5")))
check("территория сопоставлена по коду КЛАДР", v["v1"]["territory_code"] == "77" and v["v3"]["territory_code"] is None)
check("ИП: имя и ИНН не сохранены", v["v2"]["employer_is_ie"] and v["v2"]["employer_name"] is None and v["v2"]["employer_inn"] is None)
check("полный срез отметил закрытые вакансии", v["v2"]["closed_at"] and v["v3"]["closed_at"] and not v["v1"]["closed_at"])
stg = rows(eng, "stg.trudvsem_vacancies", "vacancy_id", "v1")
check("история версий в stg", len(stg) == 2)
raw_text = json.dumps(eng.get("/api/data/tables/raw.files").json(), ensure_ascii=False)
all_stg = json.dumps(rows(eng, "stg.trudvsem_vacancies"), ensure_ascii=False)
check("контакты не попали в данные", "Иванова" not in all_stg and "+7 900" not in all_stg and "hr@romashka" not in all_stg)

r2 = run(eng, {"import_dir": str(fixture)})
check("повторный импорт: файлы пропущены", r2["status"] == "success" and r2["records_received"] == 0
      and any("Новых файлов 0, импортировано раньше 3" in l["message"] for l in r2["log"]))

r3 = run(eng, {"reclassify": True})
check("пересчёт признаков по запросу", r3["status"] == "success" and r3["records_received"] == 0
      and any("Признаки пересчитаны" in l["message"] for l in r3["log"]),
      f"{r3['status']} {[l['message'] for l in r3['log']][-5:]}")

end = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=10, minute=20, second=0, microsecond=0)
window = {"date_from": (end - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S"), "date_to": end.strftime("%Y-%m-%dT%H:%M:%S")}
r3 = run(eng, window)
check("выборочное окно API загружено", r3["status"] in ("success", "partial") and r3["records_received"] > 0,
      f"{r3['status']} {r3['error_message']} received={r3['records_received']}")
print(f"     окно API: получено {r3['records_received']}, новых {r3['records_inserted']}, отклонено {r3['records_rejected']}")
r4 = run(eng, window)
# В живом API записи сдвигаются между страницами, повтор окна может подобрать единичные пропуски
check("повтор окна: новых не более 1%", r4["status"] in ("success", "partial")
      and r4["records_inserted"] <= max(1, r4["records_received"] // 100),
      str({k: r4[k] for k in ("records_received", "records_inserted", "records_updated")}))
check("выборочное окно не сдвигает метку", r4["watermark_after"] == r1["watermark_after"])

tables = {f"{t['schema']}.{t['name']}" for t in eng.get("/api/data/tables").json()}
check("инженер видит слои raw/stg/core/meta", {"raw.files", "stg.trudvsem_vacancies", "core.vacancies", "meta.load_runs"} <= tables)
ana_tables = {f"{t['schema']}.{t['name']}" for t in ana.get("/api/data/tables").json()}
check("аналитику не видны raw/stg/core", not any(t.startswith(("raw.", "stg.", "core.")) for t in ana_tables), str(ana_tables))
check("аналитик не читает ядро напрямую", ana.get("/api/data/tables/core.vacancies").status_code == 404)
met = httpx.Client(base_url=BASE, headers=H, timeout=60)
met.post("/api/auth/login", json={"login": "met", "password": "Methodist123"})
check("методисту вкладка недоступна", met.get("/api/data/tables").status_code == 403)
check("без входа данные недоступны", httpx.Client(base_url=BASE, headers=H).get("/api/data/tables").status_code == 401)
check("имя таблицы с внедрением SQL отклонено", eng.get("/api/data/tables/core.vacancies;drop table x").status_code == 404)
check("неизвестный столбец фильтра отклонён",
      eng.get("/api/data/tables/core.vacancies", params={"filter_column": "x;--", "filter_value": "1"}).status_code == 422)
sorted_rows = eng.get("/api/data/tables/core.key_rate", params={"order_by": "rate_date", "desc": "true", "limit": 1}).json()["rows"]
part = eng.get("/api/data/tables/core.territories", params={"filter_column": "name", "filter_value": "МОСК"}).json()["total_filtered"]
whole = eng.get("/api/data/tables/core.territories", params={"filter_column": "name", "filter_value": "Москва", "filter_exact": True}).json()
check("отбор без учёта регистра кириллицы и по полному совпадению", part >= 2 and whole["total_filtered"] == 1, f"{part}, {whole['total_filtered']}")
check("сортировка", sorted_rows and sorted_rows[0]["rate_date"] >= "2026-09-01", str(sorted_rows))
csv = eng.get("/api/data/tables/core.key_rate/export", params={"fmt": "csv"})
check("выгрузка CSV", csv.status_code == 200 and csv.text.lstrip("﻿").startswith("rate_date;rate") and csv.text.count("\n") > 3000)
xlsx = eng.get("/api/data/tables/core.territories/export", params={"fmt": "xlsx"})
check("выгрузка XLSX", xlsx.status_code == 200 and xlsx.content[:2] == b"PK" and "spreadsheet" in xlsx.headers["content-type"])
filtered = eng.get("/api/data/tables/core.territories/export", params={"fmt": "csv", "filter_column": "parent_code", "filter_value": "FD-URAL"})
check("выгрузка с фильтром", filtered.text.count("\n") == 7, filtered.text[:300])
audit = admin.get("/api/admin/audit").json()["rows"]
check("выгрузки попадают в аудит", sum(a["action"] == "data.exported" for a in audit) >= 3)

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
