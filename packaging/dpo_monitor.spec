# -*- mode: python ; coding: utf-8 -*-
# pyinstaller packaging/dpo_monitor.spec --noconfirm → dist/DPOAnalytics/
# Рабочий каталог остаётся %PROGRAMDATA%\DPOMonitor, чтобы не переносить накопленные данные
import sys
from pathlib import Path

import pgserver
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
PG_INSTALL = Path(pgserver.__file__).parent / "pginstall"

datas = [
    (str(ROOT / "sql"), "sql"),
    (str(ROOT / "frontend"), "frontend"),
    (str(ROOT / "config"), "config"),
    (str(ROOT / "certs"), "certs"),
]
# Бинарники PostgreSQL без заголовков и документации
for sub in ("bin", "lib", "share"):
    if (PG_INSTALL / sub).exists():
        datas.append((str(PG_INSTALL / sub), f"pginstall/{sub}"))

binaries = []
hiddenimports = (collect_submodules("uvicorn") + collect_submodules("dpo_monitor")
                 # модели прогноза импортируются внутри функций
                 + collect_submodules("statsmodels.tsa.statespace") + collect_submodules("sklearn.ensemble"))
# Метаданные нужны apscheduler для entry points, tzdata – для zoneinfo на Windows
for package in ("psycopg", "psycopg_binary", "argon2", "apscheduler", "tzdata", "tzlocal"):
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hiddenimports += h
datas += copy_metadata("APScheduler")

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "PyInstaller", "pgserver", "matplotlib", "IPython", "notebook"],
    noarchive=False,
)
# Системные библиотеки есть в Windows 10 и 11. PyInstaller копирует их из первой папки PATH, где они нашлись
# (Poppler, Java), и состав поставки зависел бы от программ на компьютере разработчика
a.binaries = [b for b in a.binaries if not b[0].lower().startswith(("api-ms-win-", "ucrtbase."))]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DPOAnalytics",
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="DPOAnalytics")
