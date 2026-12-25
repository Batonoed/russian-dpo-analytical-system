"""API на чистой системе. python tests/smoke_api.py http://127.0.0.1:8000"""
import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(condition)
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


admin = httpx.Client(base_url=BASE, headers=H)
anon = httpx.Client(base_url=BASE, headers=H)

r = anon.get("/api/setup/status")
check("статус первичной настройки", r.status_code == 200 and r.json()["needs_setup"] is True, r.text)
check("без сессии /me → 401", anon.get("/api/auth/me").status_code == 401)
english, russian = anon.get("/static/en/settings.js"), anon.get("/static/settings.js")
check("английская версия экранов собирается по словарю", english.status_code == 200 and "Sign out" in english.text and "Выйти" not in english.text
      and "Выйти" in russian.text and anon.get("/static/en/нет.js").status_code == 404, english.text[:200])
check("слабый пароль отклонён", anon.post("/api/setup", json={"login": "admin", "password": "123"}).status_code == 422)

r = admin.post("/api/setup", json={"login": "admin", "password": "Admin12345"})
check("мастер создаёт администратора", r.status_code == 200 and r.json()["role"] == "admin", r.text)
check("клиент узнаёт смещение часов компьютера", isinstance(r.json()["utc_offset"], int), r.text)
check("вкладки администратора", [t["id"] for t in r.json()["tabs"]] == ["users", "account", "audit", "backups", "settings"])
check("повторная настройка запрещена", anon.post("/api/setup", json={"login": "admin2", "password": "Admin12345"}).status_code == 409)

nocsrf = httpx.Client(base_url=BASE, cookies=admin.cookies)
check("запрос без CSRF-заголовка отклонён", nocsrf.post("/api/admin/users", json={}).status_code == 403)

r = admin.post("/api/admin/users", json={"login": "engineer1", "password": "Engineer123", "role": "engineer"})
check("создание инженера", r.status_code == 201, r.text)
eng_id = r.json().get("id")
r = admin.post("/api/admin/users", json={"login": "analyst1", "password": "Analyst123", "role": "analyst"})
check("создание аналитика", r.status_code == 201, r.text)
analyst_id = r.json().get("id")
check("дубликат логина (другой регистр) отклонён",
      admin.post("/api/admin/users", json={"login": "ENGINEER1", "password": "Engineer123", "role": "engineer"}).status_code == 409)
check("назначить роль admin нельзя",
      admin.post("/api/admin/users", json={"login": "x_admin", "password": "Admin12345", "role": "admin"}).status_code == 422)

users = admin.get("/api/admin/users").json()
admin_id = next(u["id"] for u in users if u["role"] == "admin")
check("список пользователей", len(users) == 3, str(users))
check("удалить администратора нельзя", admin.delete(f"/api/admin/users/{admin_id}").status_code == 409)

eng = httpx.Client(base_url=BASE, headers=H)
r = eng.post("/api/auth/login", json={"login": "Engineer1", "password": "Engineer123"})
check("вход инженера (логин без учёта регистра)", r.status_code == 200, r.text)
check("вкладки инженера", [t["id"] for t in r.json()["tabs"]][0] == "sources")
check("инженеру недоступно администрирование", eng.get("/api/admin/users").status_code == 403)

bad = httpx.Client(base_url=BASE, headers=H)
check("неверный пароль → 401", bad.post("/api/auth/login", json={"login": "analyst1", "password": "wrong"}).status_code == 401)
check("несуществующий логин → 401", bad.post("/api/auth/login", json={"login": "nobody", "password": "wrong"}).status_code == 401)
for _ in range(4):
    bad.post("/api/auth/login", json={"login": "analyst1", "password": "wrong"})
check("блокировка после 5 неудачных попыток",
      bad.post("/api/auth/login", json={"login": "analyst1", "password": "Analyst123"}).status_code == 423)
check("администратор снимает блокировку",
      admin.patch(f"/api/admin/users/{analyst_id}", json={"is_active": True}).status_code == 200)
check("вход после снятия блокировки",
      bad.post("/api/auth/login", json={"login": "analyst1", "password": "Analyst123"}).status_code == 200)

check("смена пароля инженера администратором",
      admin.patch(f"/api/admin/users/{eng_id}", json={"password": "NewPass123"}).status_code == 200)
check("сессия инженера завершена после смены пароля", eng.get("/api/auth/me").status_code == 401)

check("смена роли инженера на методиста",
      admin.patch(f"/api/admin/users/{eng_id}", json={"role": "methodist", "login": "methodist1"}).status_code == 200)
r = eng.post("/api/auth/login", json={"login": "methodist1", "password": "NewPass123"})
check("вход с новыми данными, вкладки методиста", r.status_code == 200 and r.json()["tabs"][0]["id"] == "quality", r.text)

change = lambda c, old, new: c.post("/api/auth/password", json={"current_password": old, "new_password": new}).status_code  # noqa: E731
other = httpx.Client(base_url=BASE, headers=H)
other.post("/api/auth/login", json={"login": "methodist1", "password": "NewPass123"})
check("смена своего пароля: неверный текущий, прежний и слабый отклонены",
      [change(eng, "bad", "Newest123"), change(eng, "NewPass123", "NewPass123"), change(eng, "NewPass123", "123")] == [403, 422, 422])
check("пользователь меняет свой пароль", change(eng, "NewPass123", "Newest123") == 200)
check("после смены пароля завершены все сеансы", eng.get("/api/auth/me").status_code == 401 and other.get("/api/auth/me").status_code == 401)
check("вход с новым паролем", eng.post("/api/auth/login", json={"login": "methodist1", "password": "Newest123"}).status_code == 200)
check("без входа пароль не меняется", change(httpx.Client(base_url=BASE, headers=H), "Newest123", "NewPass123") == 401)

check("неверный текущий пароль при смене своей учётной записи",
      admin.patch("/api/admin/account", json={"current_password": "bad", "login": "root"}).status_code == 403)
r = admin.patch("/api/admin/account", json={"current_password": "Admin12345", "login": "chief"})
check("администратор меняет свой логин", r.status_code == 200 and r.json()["relogin"] is False, r.text)
check("сессия сохранена после смены логина", admin.get("/api/auth/me").json()["login"] == "chief")

check("режим доступа lan сохраняется", admin.put("/api/admin/settings", json={"access_mode": "lan"}).status_code == 200)
check("недопустимый режим отклонён", admin.put("/api/admin/settings", json={"access_mode": "internet"}).status_code == 422)
admin.put("/api/admin/settings", json={"access_mode": "local"})

guest = httpx.Client(base_url=BASE, headers=H)
check("просмотр без входа выключен по умолчанию", guest.get("/api/guest/status").json() == {"enabled": False}
      and guest.get("/api/guest/start").status_code == 403)
r = admin.put("/api/admin/settings", json={"guest_enabled": True})
check("администратор включает просмотр без перезапуска", r.status_code == 200 and r.json()["restart_required"] is False, r.text)
check("режим доступа при этом не меняется", admin.get("/api/admin/settings").json()["access_mode"] == "local")
r = guest.get("/api/guest/start")
check("гость открывает просмотр", r.status_code == 200 and len(r.json()["territories"]) > 90, r.text[:200])
check("гость ищет профессию и читает свод", guest.get("/api/guest/professions", params={"q": "учитель"}).status_code == 200
      and guest.get("/api/guest/training").status_code == 200)
check("гость задаёт период", guest.get("/api/guest/professions", params={"from": "2026-10-01", "to": "2026-10-31"}).json() == {"items": []})
check("начало периода позже конца → 422", guest.get("/api/guest/professions", params={"from": "2026-10-31", "to": "2026-10-01"}).status_code == 422)
check("нет такой территории → 404", guest.get("/api/guest/training", params={"territory": "ZZ"}).status_code == 404)
check("остальные разделы гостю закрыты", all(guest.get(u).status_code == 401 for u in
      ("/api/data/tables", "/api/dashboards/map", "/api/pk/summary", "/api/admin/users", "/api/admin/settings")))
admin.put("/api/admin/settings", json={"guest_enabled": False})
check("выключение закрывает просмотр сразу", guest.get("/api/guest/start").status_code == 403)

check("удаление пользователя", admin.delete(f"/api/admin/users/{analyst_id}").status_code == 200)
check("сессия удалённого пользователя недействительна", bad.get("/api/auth/me").status_code == 401)

audit = admin.get("/api/admin/audit").json()["rows"]
check("журнал аудита пишется", len(audit) >= 10 and audit[0]["action"] == "user.deleted", str(audit[:2]))
check("пароли не попадают в аудит", "NewPass123" not in str(audit) and "Newest123" not in str(audit) and "password_hash" not in str(audit))
check("вход при блокировке записан в аудит", any(r["action"] == "auth.login_locked" for r in audit))
page = lambda **q: admin.get("/api/admin/audit", params=q).json()  # noqa: E731
first = page(limit=5)
check("журнал читается порциями", first["has_more"] and page(limit=5, before=first["rows"][-1]["id"])["rows"][0]["id"] < first["rows"][-1]["id"])
only = page(group="user.,account.", login="root") if "root" in first["logins"] else page(group="user.,account.")
check("отбор по виду действий", only["rows"] and all(r["action"].startswith(("user.", "account.")) for r in only["rows"]), str(only)[:200])

check("выход", admin.post("/api/auth/logout").status_code == 200 and admin.get("/api/auth/me").status_code == 401)
check("главная страница отдаётся", anon.get("/").status_code == 200)

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
