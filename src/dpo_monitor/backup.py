"""Резервное копирование и восстановление базы (администратор), в том числе по расписанию.

Копия делается pg_dump из поставки, поэтому версии утилиты и сервера совпадают. Сырые файлы в копию не входят.
Перед восстановлением снимается страховочная копия, при сбое база возвращается к ней.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from dpo_monitor import __version__, paths
from dpo_monitor.db import embedded, migrate, pool
from dpo_monitor.db.embedded import EXE, NO_WINDOW, SUPERUSER
from dpo_monitor.etl import service as etl_service
from dpo_monitor.settings import get_settings

log = logging.getLogger(__name__)

SUFFIX = ".dump"
AUTO_LOGIN = "расписание"
AUTO_DEFAULT = {"enabled": False, "every_days": 7, "keep": 3}
# Автоматическая копия не снимается, если после неё на диске останется меньше
FREE_RESERVE = 5 * 1024 ** 3

_job: dict | None = None
_lock = threading.Lock()


class BackupError(RuntimeError):
    pass


def backups_dir() -> Path:
    path = paths.runtime_root() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def job() -> dict | None:
    with _lock:
        return dict(_job) if _job else None


def busy() -> bool:
    with _lock:
        return bool(_job) and _job["status"] == "running"


def _start_job(kind: str, login: str, name: str | None = None) -> None:
    global _job
    with _lock:
        if _job and _job["status"] == "running":
            raise BackupError("Уже выполняется создание или восстановление копии")
        _job = {"kind": kind, "status": "running", "started_at": datetime.now(timezone.utc), "finished_at": None,
                "message": "Создание копии" if kind == "backup" else "Восстановление из копии",
                "name": name, "login": login}


def _progress(message: str) -> None:
    with _lock:
        if _job:
            _job["message"] = message
    log.info("Резервное копирование. %s", message)


def _finish(status: str, message: str, name: str | None = None) -> None:
    with _lock:
        if _job:
            _job.update(status=status, message=message, finished_at=datetime.now(timezone.utc))
            if name:
                _job["name"] = name


def _meta_path(path: Path) -> Path:
    return path.with_suffix(".json")


def list_backups() -> list[dict]:
    items = []
    for path in backups_dir().glob(f"*{SUFFIX}"):
        stat = path.stat()
        meta = {}
        if _meta_path(path).exists():
            try:
                meta = json.loads(_meta_path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
        items.append({"name": path.name, "size": stat.st_size,
                      "created_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                      "version": meta.get("version"), "note": meta.get("note"), "database": meta.get("database"),
                      "auto": bool(meta.get("auto")), "known": bool(meta)})
    return sorted(items, key=lambda item: item["created_at"], reverse=True)


def resolve(name: str) -> Path:
    """Имя копии от пользователя. Допускается только файл .dump в папке копий, без путей."""
    if not name.endswith(SUFFIX) or Path(name).name != name:
        raise BackupError("Недопустимое имя файла копии")
    path = (backups_dir() / name).resolve()
    if path.parent != backups_dir().resolve() or not path.is_file():
        raise BackupError("Файл копии не найден")
    return path


def delete(name: str) -> None:
    path = resolve(name)
    path.unlink()
    _meta_path(path).unlink(missing_ok=True)


def _tool(name: str) -> str:
    return str(embedded.current().install_dir / "bin" / f"{name}{EXE}")


def _last_error(stderr: str) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    return lines[-1][:500] if lines else "неизвестная ошибка"


def _run_tool(args: list[str], what: str) -> None:
    pg = embedded.current()
    env = dict(os.environ, PGPASSWORD=pg.credentials().superuser_password, PGCLIENTENCODING="UTF8",
               LC_MESSAGES="C", LANG="C")
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=env, creationflags=NO_WINDOW)
    if result.returncode != 0:
        raise BackupError(f"{what} не выполнено. {_last_error(result.stderr)}")


def _connection_args() -> list[str]:
    pg = embedded.current()
    return ["--host", "127.0.0.1", "--port", str(pg.port), "--username", SUPERUSER, "--no-password"]


def _create_dump(note: str | None, login: str, auto: bool = False) -> Path:
    database = get_settings().database.name
    path = backups_dir() / f"dpo-analytics-{datetime.now():%Y%m%d-%H%M%S}{SUFFIX}"
    part = path.with_suffix(".part")
    part.unlink(missing_ok=True)
    _run_tool([_tool("pg_dump"), *_connection_args(), "--dbname", database, "--format", "custom", "--compress", "6",
               "--file", str(part)], "Создание копии")
    part.replace(path)
    _meta_path(path).write_text(json.dumps(
        {"created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "version": __version__,
         "database": database, "note": note, "created_by": login, "auto": auto}, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _recreate_database() -> None:
    pg, database = embedded.current(), get_settings().database.name
    with psycopg.connect(pg.dsn("postgres", superuser=True), autocommit=True) as conn:
        conn.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(database)))
        conn.execute(sql.SQL("create database {} encoding 'UTF8' template template0").format(sql.Identifier(database)))


def _restore_dump(path: Path) -> None:
    _recreate_database()
    _run_tool([_tool("pg_restore"), *_connection_args(), "--dbname", get_settings().database.name,
               "--single-transaction", "--exit-on-error", str(path)], "Восстановление из копии")


def _resume_services() -> list[str]:
    """Пул и конвейер запускаются и после сбоя, чтобы система не осталась без базы."""
    pg, database = embedded.current(), get_settings().database.name
    migrate.ensure_database(pg, database)
    applied = migrate.apply_scripts(pg, database)
    pool.close_pool()
    pool.open_pool(pg.dsn(database))
    etl_service.start(applied)
    return applied


def _audit(action: str, login: str, details: dict) -> None:
    try:
        with pool.connection("auth") as conn:
            conn.execute(
                """insert into app.audit_log (user_login, action, object_type, object_id, details)
                   values (%s, %s, 'backup', %s, %s)""",
                (login, action, details.get("name"), Jsonb(details)))
    except Exception:  # noqa: BLE001
        log.exception("Действие %s не записано в журнал аудита", action)


def auto_settings() -> dict:
    """Расписание автоматических копий из app.settings."""
    with pool.connection("auth") as conn:
        row = conn.execute("select value from app.settings where key = 'backup.auto'").fetchone()
    return AUTO_DEFAULT | (row["value"] if row else {})


def auto_due(settings: dict, items: list[dict], now: datetime) -> bool:
    """Пора ли снимать копию. Ручная копия тоже отодвигает срок, вторая подряд не нужна."""
    if not settings["enabled"]:
        return False
    last = max((item["created_at"] for item in items), default=None)
    return last is None or now - last >= timedelta(days=settings["every_days"])


def auto_expired(items: list[dict], keep: int) -> list[str]:
    """Автоматические копии сверх последних keep. Ручные и страховочные копии не удаляются никогда."""
    auto = sorted((item for item in items if item["auto"]), key=lambda item: item["created_at"], reverse=True)
    return [item["name"] for item in auto[keep:]]


def check_auto() -> bool:
    """Снимает копию по расписанию. Возвращает, запущена ли она."""
    settings, items = auto_settings(), list_backups()
    if busy() or not auto_due(settings, items, datetime.now(timezone.utc)):
        return False
    expected = max((item["size"] for item in items[:3]), default=0)
    free = shutil.disk_usage(backups_dir()).free
    if free - expected < FREE_RESERVE:
        log.warning("Автоматическая копия не снята, на диске свободно %.1f ГБ", free / 1024 ** 3)
        return False
    start_backup("Автоматическая копия", AUTO_LOGIN, keep=settings["keep"])
    return True


def start_backup(note: str | None, login: str, keep: int | None = None) -> None:
    """keep задан у автоматической копии: сколько последних автоматических копий оставить."""
    _start_job("backup", login)

    def worker() -> None:
        try:
            _progress("Снимается копия базы данных")
            path = _create_dump(note, login, auto=keep is not None)
            size_mb = path.stat().st_size / 1024 / 1024
            _finish("success", f"Копия создана, размер {size_mb:,.0f} МБ".replace(",", " "), path.name)
            _audit("backup.created", login, {"name": path.name, "size": path.stat().st_size, "note": note})
            for name in auto_expired(list_backups(), keep) if keep is not None else []:
                delete(name)
                _audit("backup.deleted", login, {"name": name, "note": "Старая автоматическая копия"})
        except Exception as exc:  # noqa: BLE001
            log.exception("Копия не создана")
            _finish("failed", str(exc) if isinstance(exc, BackupError) else "Копия не создана, подробности в журнале")

    threading.Thread(target=worker, name="backup", daemon=True).start()


def start_restore(name: str, login: str) -> None:
    path = resolve(name)
    _start_job("restore", login, name)

    def worker() -> None:
        safety: Path | None = None
        try:
            _progress("Снимается копия текущего состояния")
            safety = _create_dump(f"перед восстановлением из {name}", login)
            _progress("Останавливается конвейер")
            etl_service.stop(marts_grace_sec=10)
            pool.close_pool()
            try:
                _progress("База пересоздаётся и наполняется из копии")
                _restore_dump(path)
            except Exception:
                _progress("Восстановление не удалось, возвращается прежнее состояние")
                _restore_dump(safety)
                raise
            _progress("База приводится к версии программы")
            applied = _resume_services()
            _finish("success", "Данные восстановлены из копии" + (", применены недостающие скрипты" if applied else "")
                    + ". Может потребоваться повторный вход")
            _audit("backup.restored", login, {"name": name, "safety_copy": safety.name, "applied": applied})
        except Exception as exc:  # noqa: BLE001
            log.exception("Восстановление не выполнено")
            message = str(exc) if isinstance(exc, BackupError) else "Восстановление не выполнено, подробности в журнале"
            if safety:
                message += f". Прежнее состояние сохранено в копии {safety.name}"
            _finish("failed", message)
        finally:
            try:
                if not pool.is_open():
                    _resume_services()
            except Exception:  # noqa: BLE001
                log.exception("Не удалось вернуть систему в рабочее состояние после восстановления")

    threading.Thread(target=worker, name="restore", daemon=True).start()


def database_size() -> int | None:
    """Объём таблиц приложения (на pg_database_size у групповых ролей нет прав)."""
    try:
        with pool.connection("admin") as conn:
            return conn.execute(
                """select coalesce(sum(pg_total_relation_size(c.oid)), 0)::bigint as size
                     from pg_class c join pg_namespace n on n.oid = c.relnamespace
                    where c.relkind in ('r', 'm') and n.nspname in ('app', 'raw', 'stg', 'core', 'mart', 'meta')"""
            ).fetchone()["size"]
    except Exception:  # noqa: BLE001 – пул закрыт на время восстановления
        return None
