"""Создание базы и применение SQL-скриптов из sql/.

Каждый скрипт применяется один раз, его контрольная сумма хранится в public.schema_migrations.
Заменяемые скрипты при изменении применяются повторно, изменение остальных требует --reset-db.
Сумма считается по коду без комментариев, поэтому правка комментариев изменением не считается.
"""
from __future__ import annotations

import hashlib
import logging

import psycopg
from psycopg import sql

from dpo_monitor import paths
from dpo_monitor.db.embedded import APP_ROLE, EmbeddedPostgres

log = logging.getLogger(__name__)

APP_SCRIPTS = ("01_create_tables.sql", "04_functions.sql", "05_procedures.sql", "06_triggers.sql", "07_roles.sql",
               "08_lineage.sql", "09_labour_market.sql", "10_forecast_models.sql", "11_vacancy_history.sql",
               "12_training_marker.sql", "13_training_coverage.sql",
               "14_demand_breakdown.sql", "15_texts.sql", "16_catch_up.sql", "17_quarantine_causes.sql",
               "18_marker_review.sql", "19_premium_anomalies.sql", "20_pk_catalog.sql", "21_pk_measures.sql",
               "22_pk_schedule.sql", "23_volume_and_bridge.sql", "24_failure_kind.sql", "25_interrupted_runs.sql",
               "26_reposts.sql", "27_rule_suspicions.sql", "28_effective_view_reposts.sql",
               "29_failure_blocked.sql", "30_coverage_adjusted.sql",
               "31_coverage_reliability.sql", "32_guest_access.sql",
               "33_guest_market_columns.sql", "34_guest_period.sql", "35_coverage_error.sql",
               "36_descriptions.sql", "37_anomaly_workdays.sql", "38_fold_case_keys.sql", "39_rank_from_top.sql",
               "40_mismatch_rank.sql", "41_run_end_times.sql", "42_form_years.sql")
REPLACEABLE_SCRIPTS = {"04_functions.sql", "05_procedures.sql", "08_lineage.sql", "10_forecast_models.sql", "15_texts.sql",
                       "21_pk_measures.sql"}

# Базы, созданные до 30.09.2026, хранят сумму всего текста: (сумма текста, сумма кода того же текста)
LEGACY_CHECKSUMS = {
    "01_create_tables.sql": ("13cfc2b0e0a09dfddfba9d35f5c58f029a0d3e875cfe9cf1b5f25ce5eb59a8f8",
                             "5966ff77ad86ae0c5390fb7e901738f1bffa17fc9d9086bedb802dc143321d22"),
    "06_triggers.sql": ("3fd1410d3076ffb72c1c5c8b8de7b104d39988d29eb0e21affcc72065a3556f1",
                        "ae611d124bc225c299e324e4adf39e7028cd6e4818cf53379b64d4c5e3fac3c0"),
    "07_roles.sql": ("efed40c487a2bcfb3a0e2c114a828d9b73904bd75ce4aee7230e924e5d8911b3",
                     "2adc7573f7960732bbbb81782ab0dc529331b148c86135adf44f258d296ca9dd"),
    "09_labour_market.sql": ("7f12c44cc7d968111147c5f359e856b44676e8834c415f0b088156d4a5973256",
                             "94d377d69f2946bd27d3be7da5fec9063190a93b3cacc6b5aa863e9ab8dd94bd"),
    "11_vacancy_history.sql": ("c1a46acc787b1f8589373dfd247807ae63038a0fc9ad075abdfd78b12bc4ff40",
                               "a8ac3eb1742966be723154d73bb5de58803ad0dc53c2c5848a0a03075f5a24f8"),
    "12_training_marker.sql": ("c8f99060001998473a131101df02fc9520d31b59d9f2110f43ca0999b4ba136f",
                               "b987f282452a60824f0eaca99d18b5ab7243e9d6d3499a7664f0e4871535db33"),
    "13_training_coverage.sql": ("2d732c7f7075a865787ff2d47e69b6bd982573a0b3f494bdc69aaa3ef9a9c03b",
                                 "21996956f7e0f3454feecd898b25a8fea8c7723c79abe95f082a0fc4549c384e"),
    "14_demand_breakdown.sql": ("f3fa545edb6e5cff6269b25859e24d22abfa46bf15fa6956800807ecd9a4408e",
                                "ddb37b3a63c1e3e44042c2f08c9c656208f0fa4b17447a8aa17a8d6ea4600612"),
    "16_catch_up.sql": ("eff4c447aa3349d0a5c910b003692377e76c8942d962ba70521fedef31a1ca3b",
                        "283c408896b6620ac98e0066b2bc844fd38eda5ef9b1ea60364951b1390c005f"),
    "17_quarantine_causes.sql": ("7f4a51aabb9a91f6c1bf8987750fef9ea42042b34cd51e8ab96887ea10466add",
                                 "1a9698d1c02856d2c0cb7d84fb39696313d6ed6ac1787d9c89a5f32a0fac1fe6"),
    "18_marker_review.sql": ("8fea76ee1f0925736a92dc6a7e434ba01da9e07a4b141674d4d9cd0ef295c7e9",
                             "96330fd0c856919a8e4aafb0f238318cacaca85d8b9b66fbf5334f049d91f701"),
    "19_premium_anomalies.sql": ("fcb3c242fb414a4a0cc110cb3300eb5f6c4326eeb4644426cad261fa6d5cf869",
                                 "2822073760ca5f3e400ae484e11cb24b53080cb601a63e48d6e24a6cadcc6432"),
    "20_pk_catalog.sql": ("8a058268be099ca32621220977ad2a1c910671e26bf7d6af86e70f09a3e85e05",
                          "edd43453ac5c7b335f4c10e8643d5d38283fbd6b0f478978b6cd0c7644f421d3"),
}


class MigrationError(RuntimeError):
    pass


def strip_comments(text: str) -> str:
    """Текст скрипта без комментариев «--», пустых строк и пробелов в конце строк."""
    out, quote, i = [], None, 0
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == quote:
                if text.startswith(quote, i + 1):  # удвоенная кавычка внутри строки
                    out.append(ch)
                    i += 1
                else:
                    quote = None
        elif ch in "'\"":
            quote = ch
            out.append(ch)
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        else:
            out.append(ch)
        i += 1
    return "\n".join(line.rstrip() for line in "".join(out).splitlines() if line.strip())


def code_checksum(text: str) -> str:
    """Контрольная сумма кода скрипта. Правка комментариев её не меняет."""
    return hashlib.sha256(strip_comments(text).encode("utf-8")).hexdigest()


def ensure_database(pg: EmbeddedPostgres, dbname: str) -> None:
    creds = pg.credentials()
    with psycopg.connect(pg.dsn("postgres", superuser=True), autocommit=True) as conn:
        exists = conn.execute("select 1 from pg_roles where rolname = %s", (APP_ROLE,)).fetchone()
        if not exists:
            log.info("Создание роли %s", APP_ROLE)
            conn.execute(sql.SQL("create role {} login noinherit password {}").format(
                sql.Identifier(APP_ROLE), sql.Literal(creds.app_password)))
        if not conn.execute("select 1 from pg_database where datname = %s", (dbname,)).fetchone():
            log.info("Создание базы данных %s", dbname)
            conn.execute(sql.SQL("create database {} encoding 'UTF8' template template0").format(sql.Identifier(dbname)))


def drop_database(pg: EmbeddedPostgres, dbname: str) -> None:
    with psycopg.connect(pg.dsn("postgres", superuser=True), autocommit=True) as conn:
        log.warning("Удаление базы данных %s", dbname)
        conn.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(dbname)))


def apply_scripts(pg: EmbeddedPostgres, dbname: str) -> list[str]:
    applied = []
    with psycopg.connect(pg.dsn(dbname, superuser=True), autocommit=True) as conn:
        conn.execute("""
            create table if not exists public.schema_migrations (
                filename   text primary key,
                checksum   text not null,
                applied_at timestamptz not null default now()
            )""")
        done = dict(conn.execute("select filename, checksum from public.schema_migrations").fetchall())
        for name in APP_SCRIPTS:
            path = paths.sql_dir() / name
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            checksum = code_checksum(text)
            if name in done:
                stored = done[name]
                legacy = LEGACY_CHECKSUMS.get(name)
                if legacy and stored == legacy[0]:
                    stored = legacy[1]
                    conn.execute("update public.schema_migrations set checksum = %s where filename = %s", (stored, name))
                if stored != checksum and name in REPLACEABLE_SCRIPTS:
                    log.info("Обновление %s (изменён, применяется повторно)", name)
                    with conn.transaction():
                        conn.execute(text)
                        conn.execute("update public.schema_migrations set checksum = %s, applied_at = now() where filename = %s",
                                     (checksum, name))
                    applied.append(name)
                    continue
                if stored != checksum:
                    raise MigrationError(f"Скрипт {name} изменён после применения, база создана другой версией. "
                                         "Пересоздайте базу, запустив программу с параметром --reset-db")
                continue
            log.info("Применение %s", name)
            with conn.transaction():
                conn.execute(text)
                conn.execute("insert into public.schema_migrations (filename, checksum) values (%s, %s)", (name, checksum))
            applied.append(name)
        _analyze_unanalyzed(conn)
    return applied


def _analyze_unanalyzed(conn) -> None:
    """Статистика таблиц, которые PostgreSQL ещё не анализировал. Малые таблицы не набирают порога автоанализа,
    и у них нет оценки числа строк (reltuples = -1). ANALYZE разрешён только владельцу, поэтому при запуске."""
    tables = conn.execute(
        """select format('%I.%I', n.nspname, c.relname) from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where c.relkind in ('r', 'm') and c.reltuples < 0
              and n.nspname in ('app', 'raw', 'stg', 'core', 'mart', 'meta')""").fetchall()
    for (table,) in tables:
        conn.execute(f"analyze {table}")
    if tables:
        log.info("Собрана статистика таблиц без оценки числа строк: %s", len(tables))


def unrefreshed_scripts(pg: EmbeddedPostgres, dbname: str) -> list[str]:
    """Скрипты, применённые позже последнего пересчёта витрин. Если запуск оборвался после применения скриптов,
    следующий запуск их уже не применяет, но пересчёт после обновления всё равно нужен."""
    with psycopg.connect(pg.dsn(dbname, superuser=True), autocommit=True) as conn:
        rows = conn.execute(
            """select filename from public.schema_migrations
                where applied_at > coalesce((select max(finished_at) from meta.mart_refreshes), '-infinity')
                order by filename""").fetchall()
    return [r[0] for r in rows]
