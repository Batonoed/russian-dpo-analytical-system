"""Контур 1-ПК, после smoke_1pk. Сопоставление версий бланка проверяется, если загружены своды 2019–2020.
python tests/smoke_pk.py http://127.0.0.1:8000
"""
import csv
import io
import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
H = {"X-Requested-With": "dpo-monitor"}
results = []


def check(name, condition, info=""):
    results.append(bool(condition))
    print(("OK   " if condition else "FAIL ") + name + (f" – {info}" if info and not condition else ""))


def login(user, password):
    client = httpx.Client(base_url=BASE, headers=H, timeout=120, transport=httpx.HTTPTransport(retries=3))
    assert client.post("/api/auth/login", json={"login": user, "password": password}).status_code == 200, user
    return client


def close(a, b, eps=1e-6):
    return a is not None and b is not None and abs(a - b) <= eps * max(1.0, abs(a), abs(b))


eng, ana, met = login("eng", "Engineer123"), login("ana", "Analyst123"), login("met", "Methodist123")
anon = httpx.Client(base_url=BASE, headers=H)

check("без входа витрины 1-ПК недоступны", anon.get("/api/pk/summary").status_code == 401)
check("методисту витрины недоступны", met.get("/api/pk/summary").status_code == 403)
check("аналитику сопоставление бланков недоступно", ana.get("/api/pk/mapping").status_code == 403)
check("вкладка «Своды 1-ПК» у аналитика", "pk" in {t["id"] for t in ana.get("/api/auth/me").json()["tabs"]})
check("неизвестная территория → 404", ana.get("/api/pk/summary", params={"territory": "XX"}).status_code == 404)
check("проверка вида выгрузки", ana.get("/api/pk/params.csv", params={"layout": "xml"}).status_code == 422)

m = met.get("/api/pk/mapping").json()
# Текущий бланк – версия с самым поздним годом действия
latest = max(m["versions"], key=lambda v: v["valid_to_year"]) if m["versions"] else None
versions = {2021 if v is latest else v["valid_from_year"]: v for v in m["versions"]}
# Разметка «Х» есть в книгах с 2018 года, у сводов РФ 2014–2017 годов все ячейки – поля ввода
check("у версий бланка есть разметка ячеек", latest and all(v["input_cells"] for v in m["versions"])
      and all(v["x_cells"] for v in m["versions"] if v["valid_from_year"] >= 2018), str(versions))
by_version = {}
for s in m["sections"]:
    agg = by_version.setdefault(s["version_id"], {"cells": 0, "defined": 0, "same": 0, "label": 0, "leaf": 0, "expert": 0, "new": 0})
    for k in agg:
        agg[k] += s[k]
current = versions[2021]["id"]
check("текущий бланк задаёт показатели по всем полям ввода",
      by_version[current]["defined"] == by_version[current]["cells"] == versions[2021]["input_cells"], str(by_version[current]))
if 2019 in versions:  # загружен прежний бланк
    previous = versions[2019]["id"]
    check("каждое поле ввода прежнего бланка сопоставлено или стало новым показателем",
          by_version[previous]["cells"] == versions[2019]["input_cells"], str(by_version[previous]))
    mapped = sum(by_version[previous][k] for k in ("same", "label", "leaf"))
    check("большая часть полей прежнего бланка сопоставлена", mapped / by_version[previous]["cells"] > 0.8,
          f"{mapped} из {by_version[previous]['cells']}")
    check("число показателей = поля текущего бланка + поля прежних бланков без пары",
          m["indicators"] == by_version[current]["cells"] + sum(v["new"] for k, v in by_version.items() if k != current),
          str(m["indicators"]))
else:
    print("     своды прежнего бланка (2019–2020) не загружены, сопоставление версий не проверяется")
    check("число показателей = поля текущего бланка", m["indicators"] == by_version[current]["cells"], str(m["indicators"]))

ind = ana.get("/api/pk/indicators", params={"q": "s2_1_r01_c03"}).json()
row = next((i for i in ind["items"] if i["code"] == "s2_1_r01_c03"), None)
# Для бланков 2014–2015 годов главный показатель задан экспертом, ряд идёт со всех загруженных лет
series_years = ind["years"]
check("главный показатель есть за все годы", row and row["last_year"] == ind["years"][-1]
      and all(str(y) in row["values"] for y in series_years), str(row)[:300])
check("ряд показателя без пропусков", row and row["years"] == len(series_years)
      and all(v["state"] in ("reported", "blank", "corrected", "rejected") for v in row["values"].values()))
search = ana.get("/api/pk/indicators", params={"q": "женщины", "section": "2.1", "limit": 5}).json()
check("поиск по наименованию и разделу", search["items"] and all(i["section_code"] == "2.1" for i in search["items"])
      and len(search["items"]) <= 5, str(search["items"][:1])[:200])

ru = ana.get("/api/pk/summary").json()
check("витрины 1-ПК заполнены", ru["ready"] and ru["params"] and ru["structure"] and ru["resources"])
check("годы подряд, при загруженном прежнем бланке в ряду есть 2019 год",
      ru["years"] == list(range(ru["years"][0], ru["years"][-1] + 1)) and (2019 not in versions or 2019 in ru["years"]), str(ru["years"]))
year = ru["year"]
params = {p["param_code"]: p for p in ru["params"]}
lam = params["lambda_total"]["value"]
check("поток обученных совпадает с панелью", close(lam, row["values"][str(year)]["value"]), f"{lam} и {row['values'][str(year)]}")
check("ряд параметра по всем годам", set(params["lambda_total"]["series"]) == {str(y) for y in ru["years"]})
series = {k: params[k]["series"] for k in ("lambda_total", "lambda_pk", "lambda_pp")}
check("ПК есть за все годы, где есть общий поток (графа «ПК / всего» старых бланков)",
      set(series["lambda_pk"]) == set(series["lambda_total"]), str(sorted(series["lambda_pk"])))
check("ПК + ПП = всего обученных, включая годы с экспертным соответствием",
      all(close(series["lambda_pk"][y] + series["lambda_pp"][y], v, 1e-3) for y, v in series["lambda_total"].items()
          if y in series["lambda_pk"] and y in series["lambda_pp"] and y < "2019"), str(series)[:300])
if any(v["valid_from_year"] in (2014, 2015) for v in m["versions"]):
    old = [v["id"] for v in m["versions"] if v["valid_from_year"] in (2014, 2015)]
    check("ключевые показатели бланков 2014–2015 годов заданы экспертом",
          all(by_version[v]["expert"] >= 30 for v in old), str({v: by_version[v] for v in old}))
check("длительность обучения по закону Литтла",
      close(params["duration_days"]["value"], 365 * params["learners_avg"]["value"] / lam), str(params["duration_days"]))
check("доля переподготовки = ПП / всего", close(params["share_pp"]["value"], params["lambda_pp"]["value"] / lam))
check("доли возрастов в сумме 1", close(sum(params[k]["value"] for k in ("share_age_under_35", "share_age_35_54", "share_age_55_plus")), 1, 1e-3))


def shares(dimension, program="all"):
    return {s["category"]: s["share"] for s in ru["structure"] if s["dimension"] == dimension and s["program"] == program}


check("ПК и ПП в сумме дают всех обученных", close(shares("program")["pk"] + shares("program")["pp"], 1, 1e-3), str(shares("program")))
for dim in ("category", "financing", "age", "sex", "education"):
    for program in ("all", "pk", "pp"):
        got = shares(dim, program)
        check(f"структура «{dim}» ({program}) в сумме 1", got and close(sum(got.values()), 1, 1e-3), str(got))
res = {r["item_code"]: r for r in ru["resources"]}
check("ресурсы в расчёте на 1000 обученных (витрина округляет до 4 знаков)",
      abs(res["staff_total"]["per_1000_trained"] - 1000 * res["staff_total"]["value"] / lam) <= 5e-5, str(res["staff_total"]))
check("персонал в ресурсах и параметрах совпадает", close(res["staff_total"]["value"], params["staff_total"]["value"]))

long = ana.get("/api/pk/params.csv", params={"years": str(year)})
check("выгрузка параметров в CSV", long.status_code == 200 and long.headers["content-type"].startswith("text/csv")
      and "filename*=UTF-8''" in long.headers.get("content-disposition", ""))
rows = list(csv.DictReader(io.StringIO(long.text)))
check("длинный формат – строка на территорию и параметр", rows and set(rows[0]) == {"year", "territory_code", "territory_name", "param_group",
                                                                                   "param_code", "param_name", "unit", "value"})
territories = {t["code"]: t for t in ru["territories"]}
flow = {r["territory_code"]: float(r["value"]) for r in rows if r["param_code"] == "lambda_total" and r["value"]}
regions = sum(v for c, v in flow.items() if territories[c]["kind"] == "region")
districts = sum(v for c, v in flow.items() if territories[c]["kind"] == "federal_district")
check("РФ = сумма округов = сумма субъектов", close(flow["RU"], regions) and close(flow["RU"], districts), f"{flow['RU']}, {districts}, {regions}")
check("CSV совпадает с витриной", close(flow["RU"], lam))
wide = ana.get("/api/pk/params.csv", params={"layout": "wide", "delimiter": "semicolon", "territories": "RU,FD-FE"})
check("широкий формат для Excel – метка UTF-8, «;» и десятичная запятая", wide.text.startswith("\ufeffyear;territory_code;")
      and "," in wide.text and "." not in wide.text.split("\n", 1)[1].replace("Федеральный", ""), wide.text[:200])
wide_rows = list(csv.reader(io.StringIO(wide.text.lstrip("\ufeff")), delimiter=";"))
fe_years = ana.get("/api/pk/summary", params={"territory": "FD-FE"}).json()["years"]  # у округов своды с 2018 года
check("широкий формат – строка на год и территорию", len(wide_rows) - 1 == len(ru["years"]) + len(fe_years), str(len(wide_rows)))
dictionary = list(csv.DictReader(io.StringIO(ana.get("/api/pk/params.csv", params={"layout": "dictionary"}).text)))
duration = next(d for d in dictionary if d["param_code"] == "duration_days")
check("справочник параметров с формулами", duration["numerator"] == "s2_1_r32_c03" and duration["scale"] == "365"
      and len(dictionary) == len(ru["params"]), str(duration))
fe = ana.get("/api/pk/summary", params={"territory": "FD-FE", "year": year}).json()
check("Бурятия и Забайкальский край в Дальневосточном округе",
      territories["03"]["federal_district_code"] == "FD-FE" and territories["75"]["federal_district_code"] == "FD-FE")
check("витрины по округу", fe["territory"]["code"] == "FD-FE" and fe["params"])

# Отбор карантина по году и доле расхождения (только чтение)
q = met.get("/api/quality/quarantine", params={"status": "open", "object_table": "core.form_1pk_values", "limit": 500}).json()
if q["items"]:
    year = q["years"][0]
    by_year = met.get("/api/quality/quarantine", params={"status": "open", "year": year, "limit": 500}).json()
    check("отбор карантина по году", by_year["items"] and all(i["record_key"].get("year") == year for i in by_year["items"])
          and by_year["found"] >= len(by_year["items"]), str(by_year["found"]))
    small = met.get("/api/quality/quarantine", params={"status": "open", "share": "le1", "limit": 500}).json()["items"]
    check("отбор по доле расхождения", all(i["deviation_share"] is not None and i["deviation_share"] <= 0.01 for i in small))
    check("решение по отбору без отбора запрещено",
          met.post("/api/quality/quarantine/filter-decision", json={"action": "accept"}).status_code == 422)
    check("аналитику решение по отбору недоступно",
          ana.post("/api/quality/quarantine/filter-decision", json={"action": "accept", "year": year}).status_code == 403)

print(f"\nИтого: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
