"""Виды сбоев загрузки и сообщение инженеру: что случилось, что система сделает сама и что делать ему."""
from __future__ import annotations

import re
import zipfile
from datetime import datetime, timedelta, timezone

import psycopg

MSK = timezone(timedelta(hours=3))

# retry – помогает ли повтор через несколько часов
KINDS: dict[str, dict] = {
    "blocked": {
        "title": "данные не доступны",
        "action": "Попробуйте скачать вручную. Скачайте файл на странице источника и загрузите его кнопкой "
                  "«Скачать вручную» в карточке загрузки",
        "retry": False},
    "maintenance": {
        "title": "сайт источника вместо файла отдаёт страницу (технические работы)",
        "action": "Действий не требуется. Если сбой держится несколько дней, откройте адрес из журнала запуска в браузере",
        "retry": True},
    "missing": {
        "title": "файла нет на сайте источника",
        "action": "Откройте страницу раздела источника и проверьте, опубликован ли файл. Если файл перенесён "
                  "в другой раздел, сообщите разработчику",
        "retry": True},
    "unavailable": {
        "title": "сайт источника не отвечает",
        "action": "Проверьте подключение к интернету и откройте сайт источника в браузере",
        "retry": True},
    "certificate": {
        "title": "сертификат сайта не прошёл проверку",
        "action": "Установите корневой сертификат Минцифры России (Russian Trusted Root CA) или обновите программу",
        "retry": False},
    "format": {
        "title": "файл не удалось разобрать, вероятно, изменился его формат",
        "action": "Сообщите разработчику номер запуска и текст ошибки из журнала, нужна доработка загрузчика",
        "retry": False},
    "params": {
        "title": "неверные параметры запуска",
        "action": "Исправьте параметры и запустите загрузку снова",
        "retry": False},
    "internal": {
        "title": "внутренняя ошибка программы",
        "action": "Посмотрите журнал запуска и системный журнал на вкладке «Логи». Если ошибка повторяется "
                  "после перезапуска программы, сообщите разработчику",
        "retry": True},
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


def engineer_message(source_name: str, kind: str | None, plan: dict | None, next_run: datetime | None = None) -> str:
    """Сообщение о последнем сбое: что случилось, что система сделает сама, что делать инженеру."""
    info = KINDS.get(kind or "internal", KINDS["internal"])
    parts = [f"{source_name} – {info['title']}."]
    mode = (plan or {}).get("mode")
    if mode == "retry":
        parts.append(f"Система повторит загрузку {_msk(plan['at'])} (повтор {plan['attempt']} из {plan['max']}).")
    elif mode == "exhausted":
        parts.append("Автоматические повторы исчерпаны"
                     + (f", следующая загрузка по расписанию {_msk(next_run)}." if next_run else "."))
    elif mode == "no_retry":
        parts.append("Повтор этот сбой не устранит"
                     + (f", следующая загрузка по расписанию {_msk(next_run)}." if next_run else "."))
    elif mode == "off":
        parts.append("Автоматический повтор отключён в настройках"
                     + (f", следующая загрузка по расписанию {_msk(next_run)}." if next_run else "."))
    elif mode == "manual":
        parts.append("Загрузка запускалась вручную, система её не повторяет.")
    parts.append(f"{info['action']}.")
    return " ".join(parts)
