"""Внешний сборщик вакансий «Работы России».

incremental – изменения с прошлого запуска минус 48 ч (портал публикует часть вакансий с опозданием),
full – полный срез. Окно делится пополам, пока выборка не уложится в лимит API.
Результат – gzip JSONL без персональных данных. Только стандартная библиотека для запуска из Планировщика.
"""
from __future__ import annotations

import argparse
import gzip
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_URL = "http://opendata.trudvsem.ru/api/v1/vacancies"
PAGE_SIZE = 100
MAX_PAGES = 100
WINDOW_LIMIT = PAGE_SIZE * MAX_PAGES
MIN_WINDOW = timedelta(seconds=1)
FULL_START = datetime(2010, 1, 1, tzinfo=timezone.utc)
LATE_ARRIVAL_LOOKBACK = timedelta(hours=48)
FULL_EVERY_DAYS = 30  # полный срез раз в месяц для выявления закрытых вакансий
REQUEST_TIMEOUT = 60
MAX_RETRIES = 6
PAUSE_BETWEEN_REQUESTS = 0.15
WORKERS = 4
USER_AGENT = "DPOAnalytics-collector/0.1"
RETRY_ATTEMPTS = 3      # попыток сбора при недоступности портала
RETRY_PAUSE_MIN = 30    # пауза между попытками, минут

PII_FIELDS = ("contact_list", "contact_person")
PII_COMPANY_FIELDS = ("email", "phone")

BASE_DIR = Path(__file__).resolve().parents[2] / "data" / "collector" / "trudvsem"

log = logging.getLogger("collector")


class ApiError(Exception):
    pass


def fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Client:
    def __init__(self) -> None:
        self.requests = 0
        self._lock = threading.Lock()

    def get(self, params: dict) -> dict:
        url = API_URL + "?" + urllib.parse.urlencode(params)
        delay = 2.0
        for attempt in range(1, MAX_RETRIES + 1):
            with self._lock:
                self.requests += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                status = str(payload.get("status"))
                if status == "200":
                    time.sleep(PAUSE_BETWEEN_REQUESTS)
                    return payload
                # «Нет результатов» приходит кодом 404 внутри JSON
                if status == "404":
                    return {"meta": {"total": 0}, "results": {}}
                raise ApiError(f"status={status} meta={payload.get('meta')}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, ApiError, json.JSONDecodeError) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    delay = max(delay, 30.0)
                log.warning("Попытка %s/%s не удалась (%s): %s", attempt, MAX_RETRIES, exc, url)
                if attempt == MAX_RETRIES:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 300.0)
        raise AssertionError("unreachable")


def strip_pii(vacancy: dict) -> dict:
    for field in PII_FIELDS:
        vacancy.pop(field, None)
    company = vacancy.get("company")
    if isinstance(company, dict):
        for field in PII_COMPANY_FIELDS:
            company.pop(field, None)
    return vacancy


def window_total(client: Client, start: datetime, end: datetime) -> int:
    payload = client.get({"limit": 1, "offset": 0, "modifiedFrom": fmt(start), "modifiedTo": fmt(end)})
    return int(payload.get("meta", {}).get("total", 0))


def collect_window(client: Client, start: datetime, end: datetime, writer, stats: dict) -> None:
    total = window_total(client, start, end)
    if total == 0:
        return
    if total > WINDOW_LIMIT and end - start > MIN_WINDOW:
        middle = start + (end - start) / 2
        collect_window(client, start, middle, writer, stats)
        collect_window(client, middle, end, writer, stats)
        return
    if total > WINDOW_LIMIT:
        stats["truncated_windows"] += 1
        log.error("Окно %s–%s: %s записей, больше лимита; часть будет пропущена", fmt(start), fmt(end), total)

    pages = min(MAX_PAGES, -(-total // PAGE_SIZE))
    fetched_at = fmt(datetime.now(timezone.utc))

    def fetch_page(page: int) -> list:
        payload = client.get({"limit": PAGE_SIZE, "offset": page, "modifiedFrom": fmt(start), "modifiedTo": fmt(end)})
        return (payload.get("results") or {}).get("vacancies") or []

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for items in pool.map(fetch_page, range(pages)):
            for item in items:
                vacancy = strip_pii(item.get("vacancy", item))
                vacancy["_fetched_at"] = fetched_at
                writer.write(json.dumps(vacancy, ensure_ascii=False) + "\n")
                stats["records"] += 1
                if stats["previous_watermark"] and vacancy.get("date_modify"):
                    try:
                        if datetime.strptime(vacancy["date_modify"], "%Y-%m-%dT%H:%M:%S%z") < stats["previous_watermark"]:
                            stats["in_lookback"] += 1
                    except ValueError:
                        pass
    stats["windows"] += 1
    if stats["windows"] % 50 == 0:
        log.info("Окон: %s, записей: %s, запросов: %s", stats["windows"], stats["records"], client.requests)


def load_state(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def acquire_lock(path: Path) -> bool:
    if path.exists():
        age = time.time() - path.stat().st_mtime
        if age < 12 * 3600:
            return False
        log.warning("Найдена устаревшая блокировка (%.0f ч), снимаю", age / 3600)
    path.write_text(str(os.getpid()), encoding="utf-8")
    return True


def run(mode: str, date_from: datetime | None, date_to: datetime | None, attempt: int = 1) -> int:
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    state_path = BASE_DIR / "state.json"
    lock_path = BASE_DIR / "collector.lock"
    journal_path = BASE_DIR / "runs.jsonl"

    if not acquire_lock(lock_path):
        log.info("Другой запуск ещё выполняется, выход")
        return 0

    started = datetime.now(timezone.utc)
    state = load_state(state_path)
    end = date_to or started
    previous = datetime.fromisoformat(state["watermark"]) if state.get("watermark") else None
    if date_from:
        start = date_from
    elif mode == "full":
        start = FULL_START
    elif previous:
        start = previous - LATE_ARRIVAL_LOOKBACK
    else:
        mode, start = "full", FULL_START
        log.info("Прошлых запусков нет — выполняю полный срез")

    out_dir = BASE_DIR / started.strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}_{mode}.jsonl.gz"
    part_path = out_path.with_name(out_path.name + ".part")

    client = Client()
    # in_lookback – записи из окна перекрытия
    stats = {"records": 0, "windows": 0, "truncated_windows": 0, "in_lookback": 0, "previous_watermark": previous}
    entry = {"started_at": fmt(started), "mode": mode, "window_from": fmt(start), "window_to": fmt(end),
             "file": str(out_path.relative_to(BASE_DIR)), "attempt": attempt}
    log.info("Старт: режим=%s, окно %s — %s", mode, fmt(start), fmt(end))
    try:
        with gzip.open(part_path, "wt", encoding="utf-8") as writer:
            collect_window(client, start, end, writer, stats)
        part_path.replace(out_path)
        status, error = ("partial" if stats["truncated_windows"] else "success"), None
        # Метка сдвигается только штатным запуском
        if date_to is None:
            state["watermark"] = end.isoformat()
            if mode == "full":
                state["last_full"] = end.isoformat()
            save_state(state_path, state)
    except Exception as exc:  # noqa: BLE001
        log.exception("Запуск завершился ошибкой")
        status, error = "failed", f"{type(exc).__name__} – {exc}"
        part_path.unlink(missing_ok=True)  # следующий сбор возьмёт окно заново
    finally:
        lock_path.unlink(missing_ok=True)

    finished = datetime.now(timezone.utc)
    entry.update({"finished_at": fmt(finished), "duration_sec": round((finished - started).total_seconds(), 1),
                  "status": status, "records": stats["records"], "windows": stats["windows"],
                  "truncated_windows": stats["truncated_windows"], "requests": client.requests, "error": error,
                  "in_lookback": stats["in_lookback"] if mode == "incremental" else None})
    with journal_path.open("a", encoding="utf-8") as journal:
        journal.write(json.dumps(entry, ensure_ascii=False) + "\n")
    log.info("Готово: %s", entry)
    return 0 if status != "failed" else 1


def parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["incremental", "full", "auto"], default="auto",
                        help=f"auto: полный срез, если его не было {FULL_EVERY_DAYS} дней, иначе инкремент")
    parser.add_argument("--from", dest="date_from", type=parse_dt, help="начало окна (для отладки)")
    parser.add_argument("--to", dest="date_to", type=parse_dt, help="конец окна (для отладки)")
    parser.add_argument("--attempts", type=int, default=RETRY_ATTEMPTS,
                        help=f"попыток при сбое штатного сбора (по умолчанию {RETRY_ATTEMPTS})")
    parser.add_argument("--retry-pause", type=int, default=RETRY_PAUSE_MIN,
                        help=f"пауза между попытками, минут (по умолчанию {RETRY_PAUSE_MIN})")
    args = parser.parse_args()

    BASE_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(BASE_DIR / "collector.log", encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )

    mode = args.mode
    if mode == "auto":
        state = load_state(BASE_DIR / "state.json")
        last_full = state.get("last_full")
        stale = not last_full or datetime.now(timezone.utc) - datetime.fromisoformat(last_full) > timedelta(days=FULL_EVERY_DAYS)
        mode = "full" if stale else "incremental"
    # Портал бывает недоступен часами, штатный сбор повторяется. Окно отладки не повторяется
    attempts = 1 if args.date_from or args.date_to else max(1, args.attempts)
    for attempt in range(1, attempts + 1):
        code = run(mode, args.date_from, args.date_to, attempt)
        if code == 0 or attempt == attempts:
            return code
        log.warning("Сбор не удался, попытка %s из %s, повтор через %s мин", attempt, attempts, args.retry_pause)
        time.sleep(args.retry_pause * 60)
    return 1


if __name__ == "__main__":
    sys.exit(main())
