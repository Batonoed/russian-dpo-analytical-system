"""Контроль качества и карантин, после smoke_marts.
python tests/smoke_quality.py http://127.0.0.1:8000
"""
import gzip
import json
import sys
import tempfile
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


def login(user, password):
    client = httpx.Client(base_url=BASE, headers=H, timeout=300)
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


def wait_run(client, run_id, timeout=600):
    """Ждёт строки «Загрузка завершена», она пишется после проверок и витрин."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/etl/runs/{run_id}").json()
        if run["status"] not in ("queued", "running") and any(l["message"].startswith("Загрузка завершена") for l in run["log"]):
            return run
        time.sleep(2)
    return run


eng, met, ana = login("eng", "Engineer123"), login("met", "Methodist123"), login("ana", "Analyst123")

rules = {r["code"]: r for r in met.get("/api/quality/rules").json()}
types = {r["check_type"] for r in rules.values()}
check("семь типов проверок и контрольные соотношения", {"completeness", "uniqueness", "validity", "type", "range",
                                                       "referential", "freshness", "control_ratio"} <= types, str(types))
caption_rules = [r for r in rules.values() if r["origin"] == "form_caption"]
check("контрольные соотношения извлечены из подписей 1-ПК", len(caption_rules) >= 100, str(len(caption_rules)))
check("проверки выполнялись после загрузок", all(r["last_status"] for r in rules.values() if r["is_enabled"]),
      str([c for c, r in rules.items() if not r["last_status"]][:5]))
check("сумма субъектов = свод по РФ", rules["pk_regions_sum_ru"]["last_status"] == "passed", str(rules["pk_regions_sum_ru"]))
r31 = next((r for r in caption_rules if r["code"].endswith("_s3_1_rows_sum_1")), None)
check("нарушение 3.1 (итог > суммы слагаемых) обнаружено", r31 and r31["failed_count"] > 50, str(r31 and r31["failed_count"]))
check("инженер видит результаты проверок", eng.get("/api/quality/rules").status_code == 200)
check("инженер не управляет правилами", eng.patch("/api/quality/rules/key_rate_range", json={"is_enabled": False}).status_code == 403)
check("аналитику проверки недоступны", ana.get("/api/quality/rules").status_code == 403)

fixture = Path(tempfile.mkdtemp(prefix="dpo_quality_"))
common = {"creation-date": "2026-09-01", "_fetched_at": "2026-09-10T08:00:00Z", "region": {"region_code": "5000000000000"},
          "job-name": "Продавец-кассир", "requirements": "Опыт работы", "duty": "Работа с кассой", "salary_min": 45000,
          "salary_max": 55000, "source": "Вакансия работодателя", "category": {"specialisation": "Продажи, закупки, снабжение, торговля"},
          "company": {"inn": "7707083893", "name": "ООО Сеть"},
          "addresses": {"address": [{"location": "Московская область, г. Химки, ул. Ленина, д. 1"}]}}
rows = [
    dict(common, id="q_dup_1", date_modify="2026-09-01T10:00:00+0300"),
    dict(common, id="q_dup_2", date_modify="2026-09-05T10:00:00+0300",                                    # повторная публикация, другой регистр
         addresses={"address": [{"location": "Московская область, Г. ХИМКИ, ул. Ленина, д. 1"}]},
         **{"creation-date": "2026-09-05", "job-name": "ПРОДАВЕЦ-КАССИР"}),
    dict(common, id="q_other_shop", date_modify="2026-09-05T10:00:00+0300",
         addresses={"address": [{"location": "Московская область, г. Химки, ул. Мира, д. 7"}]}),           # другой магазин, не повтор
    dict(common, id="q_salary", date_modify="2026-09-05T10:00:00+0300", salary_min=5_000_000, salary_max=6_000_000,
         company={"inn": "7707000001", "name": "ООО Опечатка"}),
]
day = fixture / "2026-09-10"
day.mkdir()
with gzip.open(day / "20260910T080000Z_incremental.jsonl.gz", "wt", encoding="utf-8") as f:
    for row in rows:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
run = wait_run(eng, eng.post("/api/etl/sources/trudvsem_vacancies/runs", json={"params": {"import_dir": str(fixture)}}).json()["run_id"])
log = "\n".join(l["message"] for l in run["log"])
check("импорт с нарушениями прошёл, проверки запущены", run["status"] in ("success", "partial") and "Проверки качества" in log, log[-800:])

vac = {r["vacancy_id"]: r for r in eng.get("/api/data/tables/core.vacancies", params={"filter_column": "vacancy_id", "filter_value": "q_", "limit": 50}).json()["rows"]}
check("повторная публикация склеена", vac["q_dup_2"]["duplicate_of"] == "q_dup_1" and vac["q_dup_1"]["duplicate_of"] is None, str({k: v["duplicate_of"] for k, v in vac.items()}))
check("вакансия другого магазина сети — не повтор", vac["q_other_shop"]["duplicate_of"] is None)
effective = {r["vacancy_id"] for r in eng.get("/api/data/tables/core.vacancies_effective", params={"filter_column": "vacancy_id", "filter_value": "q_", "limit": 50}).json()["rows"]}
check("в действующих данных нет повтора и вакансии из карантина", effective == {"q_dup_1", "q_other_shop"}, str(effective))

queue = met.get("/api/quality/quarantine", params={"status": "open", "rule": "vac_salary_range"}).json()
salary_case = next((i for i in queue["items"] if i["record_key"].get("vacancy_id") == "q_salary"), None)
check("аномальная зарплата — в карантине", salary_case is not None, str(queue["items"][:2]))

cid = salary_case["id"]
check("инженер не принимает решения по карантину", eng.post(f"/api/quality/quarantine/{cid}/decision", json={"action": "accept"}).status_code == 403)
check("взять в работу", met.post(f"/api/quality/quarantine/{cid}/decision", json={"action": "take"}).json().get("status") == "in_review")
r = met.post(f"/api/quality/quarantine/{cid}/decision", json={"action": "reject"})
check("отклонение без комментария запрещено", r.status_code == 422, r.text)
r = met.post(f"/api/quality/quarantine/{cid}/decision", json={"action": "correct", "comment": "x", "corrected_value": 50000})
check("исправление значения доступно только для 1-ПК", r.status_code == 422, r.text)
r = met.post(f"/api/quality/quarantine/{cid}/decision", json={"action": "reject", "comment": "Опечатка в зарплате, запись недостоверна"})
check("отклонение с комментарием", r.status_code == 200 and r.json()["status"] == "rejected", r.text)
r = met.post(f"/api/quality/quarantine/{cid}/decision", json={"action": "return"})
check("отклонённый случай не возвращается в очередь (триггер)", r.status_code == 409, r.text)
item = met.get(f"/api/quality/quarantine/{cid}").json()
check("история изменений и автор решения", [h["new_status"] for h in item["history"]] == ["new", "in_review", "rejected"]
      and item["decision_login"] == "met" and item["history"][-1]["changed_by"] == "met", str(item["history"]))

s = met.post("/api/quality/runs").json()
check("повторный прогон методистом идемпотентен", s["new_quarantine"] == 0 and s["rules_checked"] > 100, str(s))
check("решение сохранилось после прогона", met.get(f"/api/quality/quarantine/{cid}").json()["status"] == "rejected")

pk = met.get("/api/quality/quarantine", params={"status": "open", "object_table": "core.form_1pk_values", "limit": 10}).json()["items"]
check("случаи 1-ПК в карантине", len(pk) >= 6, str(len(pk)))
target = pk[0]
detail = met.get(f"/api/quality/quarantine/{target['id']}").json()
check("контекст случая 1-ПК: территория, строка, графа, отклонение", detail["context"] and detail["context"]["row_name"]
      and detail["context"]["col_caption"] and detail["context"]["current_deviation"] is not None, str(detail.get("context")))
k = target["record_key"]
r = met.post(f"/api/quality/quarantine/{target['id']}/decision", json={"action": "correct", "comment": "Сверено с первичной отчётностью", "corrected_value": 1234})
check("исправление значения 1-ПК", r.status_code == 200 and r.json()["status"] == "corrected", r.text)
eff = eng.get("/api/data/tables/core.form_1pk_values_effective", params={"filter_column": "quarantine_id", "filter_value": str(target["id"])}).json()["rows"]
check("исправленное значение действует в данных", eff and float(eff[0]["value"]) == 1234 and eff[0]["row_no"] == k["row_no"], str(eff))
ids = [i["id"] for i in pk[1:6]]
r = met.post("/api/quality/quarantine/bulk", json={"ids": ids, "action": "accept", "comment": "Особенность бланка: итог включает категории без разбивки"})
check("групповое решение", r.status_code == 200 and r.json()["updated"] == 5, r.text)

groups = met.get("/api/quality/quarantine/groups").json()
check("случаи сведены по причинам", groups and all(g["open"] > 0 and g["cause"] for g in groups), str(groups[:2]))
ratio = next((g for g in groups if g["can_exclude"]), None)
check("группа контрольного соотношения – графа бланка с подписью", ratio and ratio["index"] is not None and ratio["cause_label"],
      str(ratio))
listed = met.get("/api/quality/quarantine", params={"status": "open", "rule": ratio["rule_code"], "cause": ratio["cause"],
                                                    "limit": 500}).json()
check("отбор случаев по причине", len(listed["items"]) == ratio["open"], f'{len(listed["items"])} из {ratio["open"]}')

other = next((g for g in groups if (g["rule_code"], g["cause"]) != (ratio["rule_code"], ratio["cause"])), None)
r = met.post("/api/quality/quarantine/group", json={"rule_code": other["rule_code"], "cause": other["cause"],
                                                    "action": "accept", "comment": "Значения сверены со сводом"})
check("решение по всей группе", r.status_code == 200 and r.json()["updated"] == other["open"], r.text)

before = next(x for x in met.get("/api/quality/rules", params={"origin": "form_caption"}).json() if x["code"] == ratio["rule_code"])
r = met.post(f"/api/quality/rules/{ratio['rule_code']}/exceptions",
             json={"index": ratio["index"], "comment": "Графа заполняется по другому правилу, расхождение – особенность отчётности"})
check("исключение графы из контрольного соотношения", r.status_code == 200 and r.json()["closed"] == ratio["open"], r.text)
check("случаи исключённой графы закрыты",
      not met.get("/api/quality/quarantine", params={"status": "open", "rule": ratio["rule_code"], "cause": ratio["cause"]}).json()["items"])
check("исключение доступно только для соотношений бланка",
      met.post("/api/quality/rules/vac_salary_range/exceptions", json={"index": 1, "comment": "проверка"}).status_code == 422)
met.post("/api/quality/runs")
after = next(x for x in met.get("/api/quality/rules", params={"origin": "form_caption"}).json() if x["code"] == ratio["rule_code"])
check("исключённая графа больше не проверяется", after["checked_count"] < before["checked_count"]
      and (after["details"] or {}).get("excluded"), f'{before["checked_count"]} → {after["checked_count"]}, {after["details"]}')
check("случаи по исключённой графе заново не заводятся",
      not met.get("/api/quality/quarantine", params={"status": "open", "rule": ratio["rule_code"], "cause": ratio["cause"]}).json()["items"])
r = met.delete(f"/api/quality/rules/{ratio['rule_code']}/exceptions/{ratio['index']}")
check("исключение отменяется", r.status_code == 200, r.text)
check("правило без исключений проверяет графу снова",
      not (next(x for x in met.get("/api/quality/rules", params={"origin": "form_caption"}).json()
                if x["code"] == ratio["rule_code"])["params"].get("exceptions")))

versions = met.get("/api/quality/form-versions").json()
check("версии бланка с контрольными соотношениями", versions and sum(v["control_ratios"] for v in versions) == len(caption_rules),
      str([(v["valid_from_year"], v["control_ratios"]) for v in versions]) + f", правил {len(caption_rules)}")
sec = met.get(f"/api/quality/form-versions/{versions[0]['id']}/sections/2.1").json()
check("раздел бланка: строки, графы, правила", len(sec["rows"]) >= 30 and len(sec["columns"]) >= 8 and len(sec["rules"]) >= 5)
summary = ana.get("/api/data/tables/mart.quality_summary", params={"limit": 500})
check("сводка качества в витринах", summary.status_code == 200 and len(summary.json()["rows"]) >= 100, summary.text[:200])
check("аналитику карантин недоступен", ana.get("/api/quality/quarantine").status_code == 403)

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
