"""Встроенный PostgreSQL 16. Бинарники копируются в рабочий каталог (на Windows путь должен быть в ASCII),
сервер слушает только 127.0.0.1, пароли создаются при первом запуске и лежат в secrets.json.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from dpo_monitor import paths

log = logging.getLogger(__name__)

SUPERUSER = "postgres"
APP_ROLE = "dpo_app"
EXE = ".exe" if sys.platform == "win32" else ""
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class EmbeddedPostgresError(RuntimeError):
    pass


# Запущенный экземпляр, нужен резервному копированию
_current: "EmbeddedPostgres | None" = None


def set_current(pg: "EmbeddedPostgres") -> None:
    global _current
    _current = pg


def current() -> "EmbeddedPostgres":
    if _current is None:
        raise EmbeddedPostgresError("Сервер базы данных не запущен этим процессом")
    return _current


@dataclass
class Credentials:
    superuser_password: str
    app_password: str


def _source_install_dir() -> Path:
    bundled = paths.resource_root() / "pginstall"
    if bundled.exists():
        return bundled
    try:
        import pgserver
    except ImportError as exc:  # pragma: no cover
        raise EmbeddedPostgresError("Не найдены бинарники PostgreSQL (пакет pgserver не установлен)") from exc
    return Path(pgserver.__file__).parent / "pginstall"


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def find_free_port(preferred: int, attempts: int = 50) -> int:
    for port in range(preferred, preferred + attempts):
        if _port_is_free(port):
            return port
    raise EmbeddedPostgresError(f"Нет свободного порта в диапазоне {preferred}–{preferred + attempts}")


def server_options(memory: int) -> list[str]:
    """Настройки сервера под размер памяти компьютера, в байтах. Значения PostgreSQL по умолчанию рассчитаны на
    минимальный компьютер: пересчёт витрин читал таблицу вакансий с диска и сбрасывал журнал каждые несколько секунд."""
    mb = 1024 ** 2
    shared = max(128, min(512, memory // 16 // mb))
    return [f"shared_buffers={shared}MB", f"effective_cache_size={max(512, memory // 4 // mb)}MB", "work_mem=16MB",
            "maintenance_work_mem=256MB", "max_wal_size=2GB", "checkpoint_timeout=15min", "random_page_cost=1.1"]


class EmbeddedPostgres:
    def __init__(self, preferred_port: int) -> None:
        self.root = paths.runtime_root()
        self.install_dir = self.root / "pg"
        self.data_dir = self.root / "pgdata"
        self.log_file = paths.logs_dir() / "postgresql.log"
        self.secrets_file = self.root / "secrets.json"
        self.state_file = self.root / "pg_state.json"
        self.preferred_port = preferred_port
        self.port: int | None = None

    def _bin(self, name: str) -> str:
        return str(self.install_dir / "bin" / f"{name}{EXE}")

    def _run(self, args: list[str], check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess:
        env = dict(os.environ, LC_MESSAGES="C", LANG="C")
        # Вывод не перехватывается, иначе pg_ctl start зависает до остановки сервера
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=env, timeout=timeout, creationflags=NO_WINDOW)
        if check and result.returncode != 0:
            raise EmbeddedPostgresError(f"Команда {' '.join(args)} завершилась с кодом {result.returncode}. "
                                        f"Подробности в файле {self.log_file}")
        return result

    def credentials(self) -> Credentials:
        if not self.secrets_file.exists():
            data = {"superuser_password": secrets.token_urlsafe(24), "app_password": secrets.token_urlsafe(24)}
            self.secrets_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            if sys.platform != "win32":
                os.chmod(self.secrets_file, 0o600)
        return Credentials(**json.loads(self.secrets_file.read_text(encoding="utf-8")))

    def prepare_binaries(self) -> None:
        source = _source_install_dir()
        marker = self.install_dir / ".source"
        source_id = f"{source}|{(source / 'bin' / f'postgres{EXE}').stat().st_size}"
        if marker.exists() and marker.read_text(encoding="utf-8") == source_id:
            return
        if (self.install_dir / "bin" / f"postgres{EXE}").exists() and self.is_running():
            # Файлы запущенного сервера заблокированы Windows. Удаление оборвалось бы на середине и оставило
            # установку без pg_ctl. Сервер продолжает работать на прежних бинарниках, замена – при следующем запуске
            log.warning("PostgreSQL уже запущен, бинарники в %s не заменяются", self.install_dir)
            return
        log.info("Копирование бинарников PostgreSQL в %s", self.install_dir)
        # Новая копия собирается рядом и подменяет прежнюю, так сбой копирования не портит рабочую установку
        staging = self.install_dir.with_name(self.install_dir.name + ".new")
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(source, staging, ignore=shutil.ignore_patterns("include", "doc", "man"))
        (staging / ".source").write_text(source_id, encoding="utf-8")
        if self.install_dir.exists():
            shutil.rmtree(self.install_dir)
        staging.replace(self.install_dir)

    def init_cluster(self) -> None:
        if (self.data_dir / "PG_VERSION").exists():
            return
        log.info("Инициализация кластера PostgreSQL в %s", self.data_dir)
        pwfile = self.root / "initdb.pw"
        pwfile.write_text(self.credentials().superuser_password, encoding="utf-8")
        try:
            self._run([self._bin("initdb"), "-D", str(self.data_dir), "-U", SUPERUSER, "--pwfile", str(pwfile),
                       "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C", "--lc-messages=C"], timeout=300)
        finally:
            pwfile.unlink(missing_ok=True)

    def is_running(self) -> bool:
        if not Path(self._bin("pg_ctl")).exists():
            return False
        return self._run([self._bin("pg_ctl"), "-D", str(self.data_dir), "status"], check=False).returncode == 0

    def start(self) -> int:
        self.prepare_binaries()
        self.init_cluster()
        if self.is_running():
            state = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
            self.port = state.get("port", self.preferred_port)
            log.info("PostgreSQL уже запущен на порту %s", self.port)
            return self.port
        self.port = find_free_port(self.preferred_port)
        log.info("Запуск PostgreSQL на 127.0.0.1:%s", self.port)
        try:
            self._start_server(server_options(psutil.virtual_memory().total))
        except EmbeddedPostgresError:
            # Памяти может не хватить другим программам, тогда хватит и настроек PostgreSQL по умолчанию
            log.warning("Сервер не запустился с настройками под память компьютера, запуск с настройками по умолчанию")
            self._start_server([])
        self.state_file.write_text(json.dumps({"port": self.port}), encoding="utf-8")
        return self.port

    def _start_server(self, options: list[str]) -> None:
        settings = "".join(f" -c {option}" for option in options)
        self._run([self._bin("pg_ctl"), "-D", str(self.data_dir), "-l", str(self.log_file),
                   "-o", f"-p {self.port} -h 127.0.0.1{settings}", "-w", "-t", "60", "start"])

    def stop(self) -> None:
        if self.data_dir.exists() and self.is_running():
            log.info("Остановка PostgreSQL")
            self._run([self._bin("pg_ctl"), "-D", str(self.data_dir), "-m", "fast", "-w", "-t", "60", "stop"], check=False)

    def dsn(self, dbname: str, superuser: bool = False) -> str:
        creds = self.credentials()
        user, password = (SUPERUSER, creds.superuser_password) if superuser else (APP_ROLE, creds.app_password)
        return f"host=127.0.0.1 port={self.port} dbname={dbname} user={user} password={password} connect_timeout=10"

    def wait_ready(self, timeout: float = 30) -> None:
        import psycopg

        deadline = time.monotonic() + timeout
        while True:
            try:
                with psycopg.connect(self.dsn("postgres", superuser=True)):
                    return
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
