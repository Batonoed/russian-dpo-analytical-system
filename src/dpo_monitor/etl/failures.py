"""Виды сбоев загрузки и сообщение инженеру: что случилось, что система сделает сама и что делать ему."""
from __future__ import annotations

import re
import zipfile
from datetime import datetime, timedelta, timezone

import psycopg

MSK = timezone(timedelta(hours=3))

# retry – помогает ли повтор через несколько часов
KINDS: dict[str, dict] = {
    # Сообщение инженеру из трёх коротких фраз: что случилось, в чём причина, что делать.
    # title – причина для журнала загрузок, подробности сбоя остаются в карточке запуска
    "blocked": {"what": "Свод не загружен.", "title": "Сайт закрыл доступ к файлу.",
                "action": "Скачайте свод вручную.", "retry": False},
    "maintenance": {"what": "Файл не получен.", "title": "На сайте технические работы.",
                    "action": "Повторите загрузку позже.", "retry": True},
    "missing": {"what": "Файл не найден.", "title": "Файл не опубликован или перенесён.",
                "action": "Проверьте страницу источника.", "retry": True},
    "unavailable": {"what": "Сайт не отвечает.", "title": "Нет связи с сайтом.",
                    "action": "Проверьте подключение к интернету.", "retry": True},
    "certificate": {"what": "Сайт не прошёл проверку.", "title": "Нет сертификата Минцифры.",
                    "action": "Установите Russian Trusted Root CA.", "retry": False},
    "format": {"what": "Файл не разобран.", "title": "Изменился формат файла.",
               "action": "Сообщите разработчику номер запуска.", "retry": False},
    "params": {"what": "Загрузка не запущена.", "title": "Неверные параметры.",
               "action": "Исправьте параметры и запустите снова.", "retry": False},
    "internal": {"what": "Загрузка прервана.", "title": "Ошибка программы.",
                 "action": "Перезапустите программу.", "retry": True},
}


def _format_errors() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = [zipfile.BadZipFile, KeyError, ValueError, IndexError]
    try:
        from openpyxl.utils.exceptions import InvalidFileException
        errors.append(InvalidFileException)
    except ImportError:  # pragma: no cover
        pass
    try:
        from xlrd import XLRDError
        errors.append(XLRDError)
    except ImportError:  # pragma: no cover
        pass
    return tuple(errors)


def classify(exc: BaseException) -> str:
    """Вид сбоя для исключения загрузчика, кроме SourceUnavailable и RunParamsError (у них вид задан)."""
    if isinstance(exc, psycopg.Error):
        return "internal"
    if isinstance(exc, _format_errors()):
        return "format"
    return "internal"


def kind_of(run: dict) -> str | None:
    """Вид сбоя запуска. У запусков до появления error_kind он восстанавливается по тексту ошибки."""
    if run.get("status") != "failed":
        return None
    if run.get("error_kind"):
        return run["error_kind"]
    text = run.get("error_message") or ""
    if re.search(r"HTTP 404|HTTP 410|книги нет на сайте|Не загружены книги", text):
        return "missing"
    if "noaccess." in text or "Данные не доступны" in text:
        return "blocked"
    if re.search(r"страницу HTML|технические работы", text):
        return "maintenance"
    if "сертификат" in text:
        return "certificate"
    if re.search(r"недоступен после|HTTP \d{3}|Timeout|ConnectError", text):
        return "unavailable"
    if re.search(r"BadZipFile|InvalidFileException|XLRDError|KeyError|ValueError|IndexError", text):
        return "format"
    return "internal"


def retry_plan(runs: list[dict], after_hours: int, max_retries: int) -> dict | None:
    """Что система сделает после сбоя. runs – последние запуски источника без отменённых, новые первыми.
    mode: retry – повтор в at (попытка attempt из max), exhausted – повторы исчерпаны, no_retry – повтор
    не поможет, manual – ручную загрузку система не повторяет. None – последний запуск не завершился ошибкой."""
    if not runs or runs[0]["status"] != "failed":
        return None
    last = runs[0]
    if last["trigger_type"] != "schedule":
        return {"mode": "manual"}
    kind = last.get("error_kind")
    # Вид прежних запусков восстановлен по тексту и неточен, их повтор не запрещается
    if kind is not None and not KINDS.get(kind, KINDS["internal"])["retry"]:
        return {"mode": "no_retry"}
    failed = 0
    for run in runs:
        if run["status"] != "failed" or run["trigger_type"] != "schedule":
            break
        failed += 1
    if failed > max_retries:
        return {"mode": "exhausted"}
    return {"mode": "retry", "at": last["finished_at"] + timedelta(hours=after_hours), "attempt": failed,
            "max": max_retries}


def _msk(moment: datetime) -> str:
    return f"{moment.astimezone(MSK):%d.%m.%Y %H:%M} МСК"


def engineer_message(kind: str | None, plan: dict | None, year: int | None = None) -> str:
    """Сообщение о последнем сбое: что случилось, в чём причина, что делать (или когда система повторит сама).
    Источник в сообщение не входит, его показывает строка таблицы или заголовок уведомления."""
    info = KINDS.get(kind or "internal", KINDS["internal"])
    what = f"Свод 1-ПК за {year} г. не загружен." if kind == "blocked" and year else info["what"]
    mode = (plan or {}).get("mode")
    action = f"Система повторит загрузку {_msk(plan['at'])}." if mode == "retry" else info["action"]
    return f"{what} {info['title']} {action}"
