"""Резервное копирование и восстановление.
python tests/smoke_backup.py http://127.0.0.1:8000 [логин администратора] [пароль]
"""
import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" – {info}" if info and not condition else ""))


def login(user, password):
    client = httpx.Client(base_url=BASE, headers=H, timeout=600)
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


def try_login(user, password):
    """Аналитик есть не в каждой системе."""
    client = httpx.Client(base_url=BASE, headers=H, timeout=600)
    ok = client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200
    return client if ok else None


def wait_job(client, timeout=2400, answers=None):
    """Ждёт окончания работы. answers – коды и сообщения, которые система давала в это время."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            response = client.get("/api/admin/backups")
            if answers is not None:
                answers.add((response.status_code, response.json().get("detail")))
            job = response.json().get("job")
            if job:
                last = job
                if job["status"] != "running":
                    return job
        except Exception:  # noqa: BLE001 – соединение могло оборваться
            pass
        time.sleep(0.5 if answers is not None else 3)
    return last or {"status": "timeout", "message": "не дождались"}


ADMIN = (sys.argv[2], sys.argv[3]) if len(sys.argv) > 3 else ("admin", "Admin12345")
admin = login(*ADMIN)
ana = try_login("ana", "Analyst123") or try_login("analyst1", "Analyst123")

if ana:
    check("аналитику копии недоступны", ana.get("/api/admin/backups").status_code == 403)
state = admin.get("/api/admin/backups").json()
check("папка копий и размер базы известны", state["directory"].endswith("backups") and state["database_size"] > 0,
      str(state)[:200])
before = {item["name"] for item in state["items"]}

started = time.time()
r = admin.post("/api/admin/backups", json={"note": "проверка"})
check("создание копии запускается", r.status_code == 202 and r.json()["job"]["status"] == "running", r.text[:200])
check("вторая работа одновременно не запускается", admin.post("/api/admin/backups", json={}).status_code == 409)
job = wait_job(admin)
check("копия создана", job["status"] == "success", str(job))
print(f"     копия снята за {time.time() - started:.0f} с")

items = admin.get("/api/admin/backups").json()["items"]
fresh = [item for item in items if item["name"] not in before]
check("копия в списке с версией и примечанием",
      len(fresh) == 1 and fresh[0]["version"] and fresh[0]["note"] == "проверка" and fresh[0]["size"] > 100_000,
      str(fresh))
name = fresh[0]["name"]

downloaded = admin.get(f"/api/admin/backups/{name}")
check("копия скачивается целиком", downloaded.status_code == 200 and len(downloaded.content) == fresh[0]["size"],
      f'{downloaded.status_code}, {len(downloaded.content)} из {fresh[0]["size"]}')
check("посторонний файл не отдаётся", admin.get("/api/admin/backups/secrets.json").status_code == 404)
check("выход за пределы папки не проходит", admin.get("/api/admin/backups/..%2Fsecrets.json").status_code in (400, 404))

users_before = len(admin.get("/api/admin/users").json())
r = admin.post(f"/api/admin/backups/{name}/restore")
check("восстановление запускается", r.status_code == 202, r.text[:200])
started, answers = time.time(), set()
job = wait_job(admin, answers=answers)
check("восстановление завершилось успехом", job["status"] == "success", str(job))
check("пока база пересоздаётся, система об этом сообщает",
      any(code == 503 and "Идёт восстановление" in (text or "") for code, text in answers)
      and not any(code == 500 for code, _ in answers), str(answers))
print(f"     восстановление заняло {time.time() - started:.0f} с")

check("учётные записи на месте", len(admin.get("/api/admin/users").json()) == users_before)
if ana:
    check("данные на месте", ana.get("/api/dashboards/subject", params={"territory": "RU"}).json().get("ready") is True)
check("система отвечает после восстановления", admin.get("/api/admin/backups").json()["job"]["status"] == "success")
items = admin.get("/api/admin/backups").json()["items"]
check("перед восстановлением снята страховочная копия",
      any("перед восстановлением" in (item["note"] or "") for item in items), str([i["note"] for i in items]))
check("восстановление записано в журнал аудита",
      any(row["action"] == "backup.restored" for row in admin.get("/api/admin/audit", params={"limit": 50}).json()["rows"]))

for item in items:
    if item["name"] == name or "перед восстановлением" in (item["note"] or ""):
        check(f"удаление копии {item['name']}", admin.delete(f"/api/admin/backups/{item['name']}").status_code == 200)
check("удалённых копий нет в списке",
      not [i for i in admin.get("/api/admin/backups").json()["items"] if i["name"] == name])

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
