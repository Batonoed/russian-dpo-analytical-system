"""История вакансий по версиям архива ИНИД (результат extract_vacancies.py).
На выходе ряды по дням, кривая дожития вакансий (Каплан – Майер) и сводка по годам.

python tools/inid_archive/build_history.py data/research/inid/vacancy_versions.tsv.gz
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ARCHIVE_END = "2021-10-30"


def main(path: str) -> None:
    out = Path(path).parent
    con = duckdb.connect()
    con.execute("set memory_limit = '3GB'")
    con.execute(f"""
        create table vacancies as
        select identifier,
               min(try_cast(date_creation as date)) as created,
               arg_min(region, date_last_updated) as region,
               arg_min(source_type, date_last_updated) as source_type,
               bool_or(dpo_markers is not null and dpo_markers <> '') as dpo,
               max(try_cast(date_inactivation as date)) as inactivated,
               count(*) as versions
          from read_csv('{Path(path).as_posix()}', delim='\t', header=true, all_varchar=true, quote='')
         where identifier is not null and identifier <> ''
         group by identifier""")
    total, versions = con.execute("select count(*), sum(versions) from vacancies").fetchone()
    print(f"вакансий {total:,}, версий {versions:,}")

    daily = con.execute("""
        select created as day, region, count(*) as vacancies, count(*) filter (where dpo) as dpo_vacancies
          from vacancies where created is not null and region is not null
         group by 1, 2 order by 1, 2""").df()
    daily.to_csv(out / "inid_daily.csv", index=False)

    life = con.execute(f"""
        select source_type, dpo,
               datediff('day', created, least(coalesce(inactivated, date '{ARCHIVE_END}'), date '{ARCHIVE_END}')) as days,
               coalesce(inactivated, date '{ARCHIVE_END}') < date '{ARCHIVE_END}' as closed
          from vacancies
         where created >= date '2018-07-01' and created < date '{ARCHIVE_END}'""").df()
    life = life[life["days"] >= 0]
    rows = []
    for group_name, part in [("все", life)] + [(f"источник={k}", g) for k, g in life.groupby("source_type") if len(g) > 50_000] \
            + [(f"ДПО={k}", g) for k, g in life.groupby("dpo")]:
        # Каплан – Майер, S(t) = Π (1 − закрытых в день / под риском)
        counts = part.groupby("days")["closed"].agg(["sum", "count"]).sort_index()
        at_risk = counts["count"][::-1].cumsum()[::-1]
        survival = np.cumprod(1 - counts["sum"] / at_risk)
        for days in (7, 14, 28, 42, 60, 90, 120, 180, 270, 365):
            s = survival[survival.index <= days]
            rows.append({"group": group_name, "days": days, "survival": float(s.iloc[-1]) if len(s) else 1.0, "n": len(part)})
    pd.DataFrame(rows).to_csv(out / "inid_lifetime.csv", index=False)

    summary = con.execute("""
        select extract(year from created)::int as year, count(*) as vacancies,
               round(avg(dpo::int), 4) as dpo_share, round(avg((source_type = 'EMPLOYMENT_SERVICE')::int), 3) as czn_share
          from vacancies where created >= date '2017-01-01' group by 1 order by 1""").df()
    text = summary.to_string(index=False) + "\n\n" + pd.DataFrame(rows).pivot(index="days", columns="group", values="survival").round(3).to_string()
    (out / "inid_summary.txt").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main(sys.argv[1])
