"""Дашборды и происхождение показателей, после остальных сквозных проверок.
python tests/smoke_dashboards.py http://127.0.0.1:8000
"""
import sys
import time
from collections import deque

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" — {info}" if info and not condition else ""))


def login(user, password):
    client = httpx.Client(base_url=BASE, headers=H, timeout=120, transport=httpx.HTTPTransport(retries=3))
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


eng, ana, met = login("eng", "Engineer123"), login("ana", "Analyst123"), login("met", "Methodist123")
anon = httpx.Client(base_url=BASE, headers=H)

check("без входа дашборды недоступны", anon.get("/api/dashboards/subject").status_code == 401)
check("инженеру предметный дашборд недоступен", eng.get("/api/dashboards/subject").status_code == 403)
check("аналитику операционный дашборд недоступен", ana.get("/api/dashboards/ops").status_code == 403)
check("методисту происхождение недоступно", met.get("/api/dashboards/lineage").status_code == 403)
tabs = {t["id"] for t in ana.get("/api/auth/me").json()["tabs"]}
check("вкладки аналитика", {"subject-dashboard", "forecast", "marts", "lineage"} <= tabs, str(tabs))

lineage = ana.get("/api/dashboards/lineage").json()
nodes = {n["code"]: n for n in lineage["nodes"]}
edges = lineage["edges"]
parents = {c: [] for c in nodes}
children = {c: [] for c in nodes}
for e in edges:
    parents[e["to_code"]].append(e["from_code"])
    children[e["from_code"]].append(e["to_code"])


def reach(start, graph):
    seen, queue = {start}, deque([start])
    while queue:
        for n in graph[queue.popleft()]:
            if n not in seen:
                seen.add(n)
                queue.append(n)
    return seen


check("связи ссылаются на существующие узлы", all(e["from_code"] in nodes and e["to_code"] in nodes for e in edges))
LAYER_ORDER = ["source", "raw", "stg", "core", "meta", "mart", "indicator", "dashboard"]
backward = [(e["from_code"], e["to_code"]) for e in edges
            if LAYER_ORDER.index(nodes[e["from_code"]]["layer"]) > LAYER_ORDER.index(nodes[e["to_code"]]["layer"])]
check("связи ведут в тот же или более поздний слой", not backward, str(backward))
indegree = {c: len(p) for c, p in parents.items()}
queue, ordered = deque(c for c, d in indegree.items() if d == 0), 0
while queue:
    ordered += 1
    for n in children[queue.popleft()]:
        indegree[n] -= 1
        if indegree[n] == 0:
            queue.append(n)
check("схема без циклов", ordered == len(nodes), f"{ordered} из {len(nodes)}")
by_layer = lambda layer: [c for c, n in nodes.items() if n["layer"] == layer]  # noqa: E731
check("каждый показатель выводится хотя бы на один дашборд",
      all(any(nodes[d]["layer"] == "dashboard" for d in reach(i, children)) for i in by_layer("indicator")),
      str([i for i in by_layer("indicator") if not any(nodes[d]["layer"] == "dashboard" for d in reach(i, children))]))
check("у каждого показателя и дашборда есть исходный источник",
      all(any(nodes[s]["layer"] == "source" for s in reach(c, parents)) for c in by_layer("indicator") + by_layer("dashboard")))
check("начальные узлы — только источники и справочники",
      all(nodes[c]["layer"] in ("source", "core") for c, p in parents.items() if not p),
      str([c for c, p in parents.items() if not p and nodes[c]["layer"] not in ("source", "core")]))
source_codes = {s["code"] for s in eng.get("/api/etl/sources").json()}
check("узлы-источники соответствуют загрузчикам", {nodes[c]["object_ref"] for c in by_layer("source")} == source_codes,
      str({nodes[c]["object_ref"] for c in by_layer("source")} ^ source_codes))
check("для витрин — число строк и время пересчёта", all(nodes[c]["updated_at"] for c in by_layer("mart") if not c.startswith("mart.forecast_"))
      and nodes["mart.vacancy_daily"]["rows"] is not None)
check("все дашборды в реестре", set(by_layer("dashboard")) == {"dash.subject", "dash.compare", "dash.forecast", "dash.ops", "dash.pk", "dash.guest"},
      str(by_layer("dashboard")))

check("неизвестная территория → 404", ana.get("/api/dashboards/subject", params={"territory": "XX"}).status_code == 404)
check("проверка параметра периода", ana.get("/api/dashboards/subject", params={"weeks": 3}).status_code == 422)
ru = ana.get("/api/dashboards/subject", params={"weeks": 12}).json()
check("дашборд РФ заполнен", ru["ready"] and len(ru["weekly"]) == 12, str(ru.get("state")))
if ru["ready"]:
    last = ru["state"]["vacancies_last_complete_day"]
    check("последняя неделя заканчивается последним полным днём", ru["weekly"][-1]["week_end"] == last)
    check("показатель недели совпадает с рядом", ru["kpi"]["dpo_week"] == ru["weekly"][-1]["dpo_vacancies"])
    four_weeks = sum(w["dpo_vacancies"] for w in ru["weekly"][-4:])
    regions_28 = sum(r["dpo_28d"] for r in ru["regions"])
    check("сумма субъектов за 28 дней сходится с РФ", regions_28 <= four_weeks and four_weeks - regions_28 <= max(5, 0.01 * four_weeks),
          f"РФ {four_weeks}, субъекты {regions_28}")
    check("сумма округов равна сумме субъектов", sum(d["dpo_28d"] for d in ru["districts"]) == regions_28)
    shares = [a["demand_share"] for a in ru["alignment"] if a["demand_share"] is not None]
    check("доли спроса по ОКВЭД в сумме 1", not shares or abs(sum(shares) - 1) < 1e-6, str(sum(shares)))
    check("различие структур в диапазоне 0–1", all(r["mismatch_index"] is None or 0 <= r["mismatch_index"] <= 1 for r in ru["regions"]))
    # Профессии дают все вакансии с признаком, каждая вакансия учтена хотя бы по одному требованию
    check("проверка параметра окна разбивки", ana.get("/api/dashboards/subject", params={"breakdown_days": 3}).status_code == 422)
    b = ana.get("/api/dashboards/subject", params={"weeks": 12, "breakdown_days": 28}).json()["breakdown"]
    prof = {f: sum(r["vacancies"] for r in p["top"]) + p["other"] for f, p in b["professions"].items()}
    check("профессии в сумме равны вакансиям с признаком", prof["dpo"] == b["totals"]["dpo"] and prof["training"] == b["totals"]["training"],
          f"{prof} ≠ {b['totals']}")
    req = {f: sum(r["vacancies"] for r in b["requirements"] if r["feature"] == f) for f in ("dpo", "training")}
    check("каждая вакансия учтена хотя бы по одному требованию", req["dpo"] >= b["totals"]["dpo"] and req["training"] >= b["totals"]["training"],
          f"{req} против {b['totals']}")
    check("окно разбивки — 28 дней до последнего полного дня", b["to"] == last and b["days"] == 28)
    # Сравнение субъектов: те же числа, что в рейтинге дашборда
    codes = [r["code"] for r in sorted(ru["regions"], key=lambda r: -r["dpo_28d"])[:4]]
    cmp4 = ana.get("/api/dashboards/compare", params={"codes": codes}).json()
    check("сравнение: порядок и числа как в рейтинге", cmp4["codes"] == codes and all(
        i["dpo_28d"] == next(r["dpo_28d"] for r in ru["regions"] if r["code"] == i["code"]) for i in cmp4["items"]), str(cmp4["codes"]))
    check("сравнение: недели и доли заполнены", len(cmp4["weeks"]) == len(cmp4["typical"]["weekly"]) == len(cmp4["items"][0]["weekly"]) == 26
          and all(0 <= v <= 1 for i in cmp4["items"] for v in i["weekly"] if v is not None))
    check("сравнение: повтор и неизвестный код отброшены", ana.get("/api/dashboards/compare",
          params={"codes": [codes[0], codes[0], "XX"]}).json()["codes"] == codes[:1])
    check("сравнение: без выбора три субъекта, больше четырёх нельзя", len(ana.get("/api/dashboards/compare").json()["codes"]) == 3
          and ana.get("/api/dashboards/compare", params={"codes": codes + ["01"]}).status_code == 422)
    check("сравнение доступно только аналитику", eng.get("/api/dashboards/compare").status_code == 403)
    # Обеспеченность считается для субъектов и округов, для РФ нет
    check("проверка параметра раздела", ana.get("/api/dashboards/subject", params={"section": 1}).status_code == 422)
    check("для РФ обеспеченность не рассчитывается", ru["coverage"] == [])
    check("выбран раздел с наибольшим спросом", not ru["sections"] or ru["section"] == ru["sections"][0]["okved_row_no"], str(ru["section"]))
    rated = [r for r in ru["regions"] if r["coverage_log2"] is not None or r["coverage_zero"]]
    check("у оценённых субъектов есть место в разделе", all(r["rank_in_section"] and r["regions_in_section"] == len(rated) for r in rated))
    for name, key, rank in (("обеспеченность", "trained_per_vacancy", "rank_in_section"), ("обеспеченность с поправкой", "adj_log2", "adj_rank"),
                            ("доля ДПО", "dpo_share", "dpo_share_rank"), ("ДПО за 28 дней", "dpo_28d", "dpo_28d_rank"),
                            ("обучено за год", "trained_total", "trained_total_rank")):
        placed = [r for r in ru["regions"] if r[rank] and r[key] is not None]
        check(f"первое место у самого высокого значения: {name}", not placed or max(placed, key=lambda r: r[key])[key]
              == min(placed, key=lambda r: r[rank])[key], str(len(placed)))
    logs = [r["coverage_log2"] for r in rated if r["coverage_log2"] is not None]
    check("база — типичный субъект: оценки по обе стороны от ×1", len(logs) < 2 or min(logs) <= 0 <= max(logs), str(logs[:5]))
    if rated:
        region = min(rated, key=lambda r: r["rank_in_section"])
        rd = ana.get("/api/dashboards/subject", params={"territory": region["code"], "weeks": 12, "section": ru["section"]}).json()
        row = next((c for c in rd["coverage"] if c["okved_row_no"] == ru["section"]), None)
        adjusted = [r for r in ru["regions"] if r["adj_significant"] is not None]
        check("доказанность отличия согласована с интервалом", all(
            r["adj_significant"] == (r["adj_low"] > 0 or r["adj_high"] < 0) for r in adjusted), str(len(adjusted)))
        check("обеспеченность субъекта совпадает с таблицей территорий", row and row["rank_in_section"] == 1
              and row["log2_ratio"] == region["coverage_log2"], str(row))
    if ru["forecast"]:
        f = ru["forecast"]
        check("прогноз на 7 и 28 дней", f["next_7"] >= 0 and f["next_28"] >= f["next_7"] and len(f["weeks"]) == 4, str(f))
    district = next(d for d in ru["districts"] if d["dpo_28d"] > 0) if any(d["dpo_28d"] for d in ru["districts"]) else ru["districts"][0]
    fd = ana.get("/api/dashboards/subject", params={"territory": district["code"], "weeks": 12}).json()
    check("дашборд округа: 28 дней совпадают с рейтингом", sum(w["dpo_vacancies"] for w in fd["weekly"][-4:]) == district["dpo_28d"],
          f"{sum(w['dpo_vacancies'] for w in fd['weekly'][-4:])} ≠ {district['dpo_28d']}")

ops = eng.get("/api/dashboards/ops", params={"days": 14}).json()
check("все источники с оценкой свежести", {s["code"] for s in ops["sources"]} == source_codes
      and all(s["freshness"] in ("ok", "stale", "never", "disabled") for s in ops["sources"]))
check("уровни сообщений допустимы и упорядочены", [a["level"] for a in ops["alerts"]] == sorted(
    (a["level"] for a in ops["alerts"]), key=["error", "warning", "info"].index))
check("объём данных посчитан", ops["storage"]["db_bytes"] > 0 and ops["storage"]["tables"])

# Сбой загрузки сразу виден на дашборде
failed_before = sum(d["failed"] for d in ops["daily"])
run_id = eng.post("/api/etl/sources/cbr_key_rate/runs", json={"params": {"date_from": "не-дата"}}).json()["run_id"]
deadline = time.time() + 60
while time.time() < deadline:
    run = eng.get(f"/api/etl/runs/{run_id}").json()
    if run["status"] not in ("queued", "running"):
        break
    time.sleep(1)
time.sleep(1)
check("загрузка с неверным параметром завершилась ошибкой", run["status"] == "failed", run["status"])
ops = eng.get("/api/dashboards/ops", params={"days": 14}).json()
check("сбой учтён в витрине загрузок по дням", sum(d["failed"] for d in ops["daily"]) == failed_before + 1)
check("сбой в списке последних и в сообщениях", ops["problems"] and ops["problems"][0]["id"] == run_id
      and any(a["level"] == "error" and a["area"] == next(s["name"] for s in ops["sources"] if s["code"] == "cbr_key_rate")
              for a in ops["alerts"]))
cbr = next(s for s in ops["sources"] if s["code"] == "cbr_key_rate")
check("последний запуск источника — ошибка, свежесть по последней успешной", cbr["last_run_status"] == "failed" and cbr["last_success_at"])

subject = ana.get("/api/dashboards/subject", params={"territory": "RU"}).json()
premium = subject["premium"]
if not premium:  # на чистой базе мало вакансий для групп по 10
    print("     надбавка за ДПО пуста – мало вакансий для групп по 10")
check("надбавка за ДПО считается по профессиям с группами не меньше 10", all(p["vacancies_dpo"] >= 10 and p["vacancies_base"] >= 10
                                                                          for p in premium), str(premium[:2]))
check("надбавка упорядочена по убыванию", [p["premium"] for p in premium] == sorted((p["premium"] for p in premium), reverse=True))
check("надбавка равна отношению медиан", all(abs(p["premium"] - (p["median_dpo"] / p["median_base"] - 1)) < 0.001
                                              for p in premium), str(premium[:1]))
anomalies = subject["anomalies"]
check("сигналы об аномалиях сравнивают факт с интервалом", isinstance(anomalies["checked_days"], int)
      and all(a["direction"] in ("above", "below") for a in anomalies["items"]), str(anomalies)[:200])
check("день вне интервала действительно вне интервала",
      all((a["direction"] == "above" and a["actual"] > a["yhat_upper"]) or (a["direction"] == "below" and a["actual"] < a["yhat_lower"])
          for a in anomalies["items"]), str(anomalies["items"][:2]))
calendar = {r["day"][:10]: r["is_workday"] for r in eng.get("/api/data/tables/core.calendar_days", params={"limit": 1000}).json()["rows"]}
check("в сигналах только рабочие дни", all(calendar.get(a["day"], True) for a in anomalies["items"]), str(anomalies["items"][:2]))
marked = [r for r in ana.get("/api/data/tables/mart.demand_anomalies", params={"limit": 1000}).json()["rows"]]
check("рабочие дни отмечены по календарю", all(calendar.get(r["day"][:10], r["is_workday"]) == r["is_workday"] for r in marked), str(marked[:1]))

report = ana.get("/api/dashboards/report", params={"territory": "RU", "weeks": 12})
check("отчёт по территории выгружается книгой Excel", report.status_code == 200
      and report.headers["content-type"].startswith("application/vnd.openxmlformats"), report.text[:200])
check("имя файла отчёта передаётся", "filename*=UTF-8''" in report.headers.get("content-disposition", ""))
check("книга отчёта непустая", len(report.content) > 8000, str(len(report.content)))
check("инженеру отчёт недоступен", eng.get("/api/dashboards/report").status_code == 403)
try:
    from openpyxl import load_workbook
    import io

    book = load_workbook(io.BytesIO(report.content))
    check("листы отчёта", {"Отчёт", "Недельная динамика", "Спрос на обучение", "Надбавка за ДПО",
                           "Обеспеченность по ОКВЭД", "Рейтинг территорий"} <= set(book.sheetnames), str(book.sheetnames))
    weekly = book["Недельная динамика"]
    check("недельная динамика в отчёте совпадает с дашбордом",
          weekly.max_row >= 13 and weekly.cell(2, 2).value == subject["weekly"][-12]["vacancies"],
          f'{weekly.cell(2, 2).value} и {subject["weekly"][-12]["vacancies"]}')
except ImportError:
    pass

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
