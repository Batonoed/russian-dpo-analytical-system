"""Ресурсы приложения и рабочий каталог.

Рабочий каталог на Windows – папка DPOMonitor в %PROGRAMDATA%, так как PostgreSQL не запускается
из путей с кириллицей. На Linux – ~/.local/share/dpo-monitor. Переопределяется переменной DPO_HOME.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "DPOMonitor"


def resource_root() -> Path:
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle)
    return Path(__file__).resolve().parents[2]


def runtime_root() -> Path:
    override = os.environ.get("DPO_HOME")
    if override:
        root = Path(override)
    elif sys.platform == "win32":
        root = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / APP_DIR_NAME
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        root = Path(base) / "dpo-monitor"
    if sys.platform == "win32" and not str(root).isascii():
        raise RuntimeError(
            f"Рабочий каталог должен содержать только латинские символы ({root}). "
            "Укажите другой каталог в переменной окружения DPO_HOME."
        )
    root.mkdir(parents=True, exist_ok=True)
    return root


def sql_dir() -> Path:
    return resource_root() / "sql"


def frontend_dir() -> Path:
    return resource_root() / "frontend"


def certs_dir() -> Path:
    """Корневые сертификаты ведомственных УЦ, которых нет в системе."""
    return resource_root() / "certs"


def config_file() -> Path:
    return resource_root() / "config" / "config.yaml"


def logs_dir() -> Path:
    path = runtime_root() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path
