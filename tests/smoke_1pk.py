"""Загрузчик 1-ПК, после smoke_api и smoke_etl, нужна сеть.
python tests/smoke_1pk.py http://127.0.0.1:8000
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


def run(client, params, timeout=900):
    r = client.post("/api/etl/sources/minobr_1pk/runs", json={"params": params})
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/api/etl/runs/{run_id}").json()
        if data["status"] not in ("queued", "running"):
            return data
        time.sleep(3)
    return data


eng = httpx.Client(base_url=BASE, headers=H, timeout=60)
check("вход инженера", eng.post("/api/auth/login", json={"login": "eng", "password": "Engineer123"}).status_code == 200)
src = next((s for s in eng.get("/api/etl/sources").json() if s["code"] == "minobr_1pk"), None)
check("источник 1-ПК зарегистрирован", src and src["implemented"] and src["access_method"] == "file_archive")

started = time.time()
r1 = run(eng, {})
log_text = "\n".join(l["message"] for l in r1["log"])
print(f"     первая загрузка: {round(time.time() - started)} с; получено {r1['records_received']}, "
      f"добавлено {r1['records_inserted']}, отклонено {r1['records_rejected']}")
check("первая загрузка успешна", r1["status"] == "success", f"{r1['status']}: {r1['error_message']}\n{log_text[-1500:]}")
check("все книги загружены", "загружено книг 94 из 94" in log_text, log_text[-800:])
check("значения загружены", r1["records_inserted"] > 200_000, str(r1["records_inserted"]))
check("создана версия бланка", "создана новая версия бланка" in log_text)
check("метка — год свода", r1["watermark_after"] == "2025", str(r1["watermark_after"]))

r2 = run(eng, {})
log2 = "\n".join(l["message"] for l in r2["log"])
check("повторная загрузка: архив не изменился — пропуск", r2["status"] == "success" and "не изменился" in log2
      and r2["records_inserted"] == 0, log2[-500:])

r3 = run(eng, {"force": True})
log3 = "\n".join(l["message"] for l in r3["log"])
check("принудительная перезагрузка идемпотентна", r3["status"] == "success" and r3["records_inserted"] == 0
      and r3["records_updated"] == 0 and r3["records_unchanged"] > 200_000, str({k: r3[k] for k in ("status", "records_inserted", "records_updated", "records_unchanged")}))
check("перезагрузка использует ту же версию бланка", "совпадает с версией" in log3)

r4 = run(eng, {"years": [1999]})
check("несуществующий год — предупреждение, не ошибка", r4["status"] == "success"
      and any("не найден" in l["message"] for l in r4["log"]))

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
