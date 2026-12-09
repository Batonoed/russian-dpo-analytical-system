"""Точка входа. Запуск встроенной БД, применение SQL, веб-сервер и браузер.

python -m dpo_monitor [--no-browser] [--reset-db]
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time
import webbrowser

import psutil
import uvicorn

from dpo_monitor import __version__, paths
from dpo_monitor.db import embedded, migrate, pool
from dpo_monitor.db.embedded import EmbeddedPostgres, EmbeddedPostgresError, find_free_port
from dpo_monitor.etl import service as etl_service
from dpo_monitor.settings import get_settings

log = logging.getLogger("dpo_monitor")


def setup_logging(level: str) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    formatter = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(paths.logs_dir() / "app.log", maxBytes=5_000_000,
                                                        backupCount=5, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    if sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        root.addHandler(console)
    for noisy in ("httpx", "httpcore", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def lan_addresses() -> list[str]:
    addresses = set()
    for infos in psutil.net_if_addrs().values():
        for info in infos:
            if info.family == socket.AF_INET and not info.address.startswith(("127.", "169.254.")):
                addresses.add(info.address)
    return sorted(addresses)


class InstanceLock:
    """Второй экземпляр не запускается, а открывает браузер. После аварийного завершения Windows может отдать
    PID из блокировки другому процессу, поэтому экземпляр узнаётся по PID вместе со временем запуска процесса."""

    def __init__(self) -> None:
        self.path = paths.runtime_root() / "app.lock"

    def running_url(self) -> str | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            process = psutil.Process(data.get("pid", -1))
            started = data.get("started")
            if started is not None:
                same = abs(process.create_time() - started) < 1
            else:  # блокировка прежних версий без времени запуска
                same = process.name().lower().startswith(("dpoanalytics", "python"))
        except (OSError, ValueError, TypeError, psutil.Error):
            return None
        return data.get("url") if same else None

    def acquire(self, url: str) -> None:
        self.path.write_text(json.dumps({"pid": os.getpid(), "started": psutil.Process().create_time(), "url": url}),
                             encoding="utf-8")

    def release(self) -> None:
        self.path.unlink(missing_ok=True)


def read_access_mode(default: str) -> str:
    with pool.connection("auth") as conn:
        row = conn.execute("select value from app.settings where key = 'server.access_mode'").fetchone()
    return row["value"] if row else default


def open_browser_when_ready(url: str, port: int) -> None:
    def worker() -> None:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.2)
        webbrowser.open(url)

    threading.Thread(target=worker, daemon=True).start()


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def ask_yes_no(question: str) -> bool:
    if not _interactive():
        return False
    print(f"\n  {question}\n  Введите «да» для подтверждения > ", end="", flush=True)
    try:
        return input().strip().lower() in ("да", "д", "yes", "y")
    except EOFError:
        return False


def pause_before_exit() -> None:
    if _interactive():
        print(f"\n  Система не запущена. Подробности в файле {paths.logs_dir() / 'app.log'}\n  Нажмите Enter для выхода.", flush=True)
        try:
            input()
        except EOFError:
            pass


_console_handler = None  # ссылку держим, иначе сборщик мусора удалит обработчик


def on_console_close(callback) -> None:
    """Остановка при закрытии консоли Windows, где finally не выполняется (на это есть около 5 с)."""
    global _console_handler
    if sys.platform != "win32":
        return
    import ctypes

    close_events = {2, 5, 6}  # закрытие окна, выход из системы, выключение

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
    def handler(event: int) -> bool:
        if event in close_events:
            callback()
            return True
        return False

    _console_handler = handler
    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dpo-analytics", description="ДПО Аналитика")
    parser.add_argument("--no-browser", action="store_true", help="не открывать браузер")
    parser.add_argument("--reset-db", action="store_true", help="пересоздать базу данных (данные будут удалены)")
    parser.add_argument("--port", type=int, help="порт веб-интерфейса")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.logging.level)
    log.info("ДПО Аналитика %s, рабочий каталог %s", __version__, paths.runtime_root())

    lock = InstanceLock()
    existing = lock.running_url()
    if existing:
        log.info("Система уже запущена, адрес %s", existing)
        if not args.no_browser:
            webbrowser.open(existing)
        return 0

    pg = EmbeddedPostgres(settings.database.port)
    embedded.set_current(pg)
    stopped = threading.Event()

    def shutdown(marts_grace_sec: float = 30) -> None:
        if stopped.is_set():
            return
        stopped.set()
        etl_service.stop(marts_grace_sec)
        pool.close_pool()
        pg.stop()
        lock.release()
        log.info("Работа завершена")

    # Ожидание витрин короче 5 с, отведённых Windows, чтобы успеть остановить PostgreSQL
    on_console_close(lambda: shutdown(marts_grace_sec=3))
    try:
        pg.start()
        pg.wait_ready()
        if args.reset_db:
            migrate.drop_database(pg, settings.database.name)
        migrate.ensure_database(pg, settings.database.name)
        try:
            applied = migrate.apply_scripts(pg, settings.database.name)
        except migrate.MigrationError:
            if not ask_yes_no("База данных создана предыдущей версией и несовместима с текущей.\n"
                              "  Пересоздать базу? Все данные системы (учётные записи, загрузки) будут удалены."):
                raise
            migrate.drop_database(pg, settings.database.name)
            migrate.ensure_database(pg, settings.database.name)
            applied = migrate.apply_scripts(pg, settings.database.name)
        if applied:
            log.info("Применены скрипты %s", ", ".join(applied))
        else:
            # Прошлый запуск мог оборваться после применения скриптов, до пересчёта витрин
            applied = migrate.unrefreshed_scripts(pg, settings.database.name)
            if applied:
                log.info("Витрины не пересчитывались после скриптов %s", ", ".join(applied))
        pool.open_pool(pg.dsn(settings.database.name))
        etl_service.start(applied)

        access_mode = read_access_mode(settings.server.access_mode)
        host = "0.0.0.0" if access_mode == "lan" else "127.0.0.1"
        port = find_free_port(args.port or settings.server.port)
        url = f"http://127.0.0.1:{port}/"
        lock.acquire(url)

        log.info("Веб-интерфейс %s", url)
        if access_mode == "lan":
            for address in lan_addresses():
                log.info("Доступ из локальной сети по адресу http://%s:%s/", address, port)
        print(f"\n  ДПО Аналитика запущена, адрес {url}\n  Для остановки закройте это окно или нажмите Ctrl+C.\n", flush=True)

        if settings.server.open_browser and not args.no_browser:
            open_browser_when_ready(url, port)

        from dpo_monitor.api.app import create_app

        # timeout_keep_alive больше интервала опроса интерфейса, иначе гонка при закрытии соединения
        config = uvicorn.Config(create_app(), host=host, port=port, log_config=None, access_log=False, timeout_keep_alive=30)
        uvicorn.Server(config).run()
        return 0
    except (EmbeddedPostgresError, migrate.MigrationError) as exc:
        log.error("%s", exc)
        pause_before_exit()
        return 1
    except Exception:
        log.exception("Запуск завершился ошибкой")
        pause_before_exit()
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        shutdown()
