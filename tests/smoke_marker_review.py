"""Проверка словаря разметкой, после smoke_trudvsem.
python tests/smoke_marker_review.py http://127.0.0.1:8000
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


eng, met, ana = login("eng", "Engineer123"), login("met", "Methodist123"), login("ana", "Analyst123")

check("аналитику проверка словаря недоступна", ana.get("/api/quality/marker-reviews").status_code == 403)
check("инженер видит раунды", eng.get("/api/quality/marker-reviews").status_code == 200)
check("инженер не начинает раунд", eng.post("/api/quality/marker-reviews", json={"size": 40}).status_code == 403)

started = time.time()
created = met.post("/api/quality/marker-reviews", json={"size": 40})
check("выборка построена", created.status_code == 200 and created.json()["total"] >= 20, created.text[:300])
round_id = created.json()["id"]
strata_count = created.json()["strata"]
check("слои выборки: маркеры, пограничные, случайные", strata_count >= 4, str(strata_count))
check("выборка строится не дольше двух минут", time.time() - started < 120, f"{time.time() - started:.0f} с")

first = met.get(f"/api/quality/marker-reviews/{round_id}/next").json()
check("выдана вакансия для разметки", first["item"] and first["item"]["job_name"], str(first)[:300])
check("решение словаря скрыто до метки",
      not any(k in first["item"] for k in ("dpo_markers", "training_markers", "stratum")), str(first["item"].keys()))
check("текст вакансии показан", any(first["item"][f] for f in ("requirements", "duty", "qualification")), str(first["item"])[:300])

labelled, agreed = 0, 0
item = first["item"]
while item and labelled < 25:
    text = " ".join(filter(None, (item["requirements"], item["qualification"], item["duty"]))).lower()
    label = "dpo" if "повышение квалификации" in text or "переподготовк" in text else (
        "training" if "удостоверен" in text or "электробезопасност" in text else "none")
    r = met.post(f"/api/quality/marker-reviews/{round_id}/items/{item['id']}", json={"label": label, "comment": "проверка"})
    if r.status_code != 200:
        check("метка сохраняется", False, r.text)
        break
    body = r.json()
    agreed += bool(body["agreed"])
    labelled += 1
    if labelled == 1:
        check("после метки видно решение словаря", "decision" in body and "agreed" in body, r.text)
        check("метка учтена в счётчике", body["progress"]["labelled"] == 1, str(body["progress"]))
    item = met.get(f"/api/quality/marker-reviews/{round_id}/next").json()["item"]
check("размечено 25 строк", labelled == 25, str(labelled))
check("словарь совпал с автоматической меткой хотя бы частично", agreed > 0, str(agreed))

detail = met.get(f"/api/quality/marker-reviews/{round_id}").json()
summary = detail["summary"]
check("итог считается по размеченным строкам", summary["labelled"] == labelled and summary["counted"] == labelled,
      str((summary["labelled"], summary["counted"])))
check("совокупность больше выборки", summary["population"] > summary["total"] * 10, str(summary["population"]))
check("точность и полнота ДПО оценены",
      summary["estimate"]["dpo_precision"] is not None and summary["estimate"]["dpo_recall"] is not None,
      str(summary["estimate"]))
check("оценки в пределах от нуля до единицы",
      all(v is None or 0 <= v <= 1 for v in summary["estimate"].values()), str(summary["estimate"]))
check("интервалы посчитаны", any(summary["intervals"].get(k) for k in ("dpo_precision", "any_precision")),
      str(summary["intervals"])[:200])
check("слои с размерами совокупности", summary["strata"] and all(s["population"] > 0 for s in summary["strata"]))
check("точность маркеров считается", isinstance(summary["markers"], list))
check("расхождения словаря с разметкой перечислены", isinstance(summary["mistakes"], list))

r = met.post(f"/api/quality/marker-reviews/{round_id}/finish", json={"note": "Проверка автоматическая, метки условные"})
check("раунд завершается", r.status_code == 200 and r.json()["summary"]["labelled"] == labelled, r.text[:300])
check("повторное завершение запрещено",
      met.post(f"/api/quality/marker-reviews/{round_id}/finish", json={}).status_code == 409)
frozen = met.get(f"/api/quality/marker-reviews/{round_id}").json()
check("итог заморожен", frozen["status"] == "done" and frozen["metrics"] and frozen["note"], str(frozen)[:200])

rounds = met.get("/api/quality/marker-reviews").json()
current = next((r for r in rounds if r["id"] == round_id), None)
check("раунд виден в списке с версией словаря и прогрессом",
      current and current["rules_version"] and current["labelled"] == labelled, str(current)[:300])

second = met.post("/api/quality/marker-reviews", json={"size": 40})
check("следующий раунд строится", second.status_code == 200, second.text[:300])
if second.status_code == 200:
    used = {i["vacancy_id"] for i in met.get(f"/api/quality/marker-reviews/{round_id}").json()["summary"]["mistakes"]}
    items = []
    nxt = met.get(f"/api/quality/marker-reviews/{second.json()['id']}/next").json()["item"]
    if nxt:
        items.append(nxt["vacancy_id"])
    check("вакансии прошлого раунда не повторяются", not (set(items) & used), str(items))

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
