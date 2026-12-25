"""Внешний сборщик вакансий «Работы России».

Каждый запуск сначала собирает изменения с прошлого сбора (минус 48 ч, портал публикует часть вакансий с опозданием),
затем раз в 30 дней – полный срез, по которому система узнаёт о закрытых вакансиях. Окно времени делится пополам, пока
выборка не уложится в лимит API. Каждая скачанная часть сразу сохраняется в pending, поэтому после обрыва, выключения
компьютера или остановки задания сбор продолжается с недостающих частей. Полный срез может идти несколько дней.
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
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_URL = "http://opendata.trudvsem.ru/api/v1/vacancies"
PAGE_SIZE = 100
MAX_PAGES = 100
WINDOW_LIMIT = PAGE_SIZE * MAX_PAGES
MIN_WINDOW = timedelta(seconds=1)
FULL_START = datetime(2010, 1, 1, tzinfo=timezone.utc)
LATE_ARRIVAL_LOOKBACK = timedelta(hours=48)
FULL_EVERY = timedelta(days=30)      # полный срез раз в месяц для выявления закрытых вакансий
FULL_MAX_AGE = timedelta(days=14)    # недокачанный за этот срок полный срез начинается заново
PENDING_MAX_AGE = timedelta(hours=24)  # части изменений старше суток скачиваются заново из-за опоздавших публикаций
REQUEST_TIMEOUT = 120   # в часы нагрузки портал отвечает до минуты, повтор прерванного запроса обходится дороже ожидания
OUTAGE_LIMIT = 3600.0   # сколько секунд подряд повторять запрос при недоступном портале или сети
PAUSE_BETWEEN_REQUESTS = 0.15
WORKERS = 8             # портал отвечает на запрос 2–12 с, параллельные запросы его не замедляют
MAX_HOURS = 9.0         # задание Планировщика останавливается через 10 ч, полный срез прекращается сам и продолжится завтра
USER_AGENT = "DPOAnalytics-collector/0.2"
STAMP = "%Y%m%dT%H%M%S%f"

PII_FIELDS = ("contact_list", "contact_person")
PII_COMPANY_FIELDS = ("email", "phone", "contact_person")

BASE_DIR = Path(__file__).resolve().parents[2] / "data" / "collector" / "trudvsem"

log = logging.getLogger("collector")


class ApiError(Exception):
    pass


class OutOfTime(Exception):
    """Время запуска вышло, скачанные части сохранены."""


def fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now() -> datetime:
    return datetime.now(timezone.utc)


class Client:
    def __init__(self) -> None:
        self.requests = 0
        self.stop = threading.Event()  # сбор прекращён, ожидающие повтора запросы завершаются сразу
        self._lock = threading.Lock()

    def _load(self, url: str) -> dict:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))

    def get(self, params: dict) -> dict:
        url = API_URL + "?" + urllib.parse.urlencode(params)
        delay, failed_since, attempt = 2.0, None, 0
        while True:
            attempt += 1
            with self._lock:
                self.requests += 1
            try:
                payload = self._load(url)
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
                failed_since = failed_since or time.monotonic()
                if time.monotonic() - failed_since + delay > OUTAGE_LIMIT:
                    log.error("Портал недоступен дольше %.0f мин (%s)", OUTAGE_LIMIT / 60, exc)
                    raise
                log.warning("Попытка %s не удалась (%s), повтор через %.0f с: %s", attempt, exc, delay, url)
                if self.stop.wait(delay):
                    raise OutOfTime() from exc
                delay = min(delay * 2, 300.0)


def strip_pii(vacancy: dict) -> dict:
    for field in PII_FIELDS:
        vacancy.pop(field, None)
    company = vacancy.get("company")
    if isinstance(company, dict):
        for field in PII_COMPANY_FIELDS:
            company.pop(field, None)
    return vacancy


# Части. Имя файла части хранит её границы, число записей и время скачивания

def window_name(start: datetime, end: datetime, records: int, fetched: datetime) -> str:
    return f"w_{start:{STAMP}}_{end:{STAMP}}_{records}_{fetched:{STAMP}}.jsonl.gz"


def parse_window_name(name: str) -> tuple[datetime, datetime, int, datetime] | None:
    parts = name.removesuffix(".jsonl.gz").split("_")
    if len(parts) != 5 or parts[0] != "w" or not name.endswith(".jsonl.gz"):
        return None
    try:
        start, end, fetched = (datetime.strptime(v, STAMP).replace(tzinfo=timezone.utc) for v in (parts[1], parts[2], parts[4]))
        return start, end, int(parts[3]), fetched
    except ValueError:
        return None


def gaps(start: datetime, end: datetime, covered: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Промежутки окна [start, end], для которых нет скачанных частей."""
    result, cursor = [], start
    for s, e in sorted(covered):
        if s > cursor:
            result.append((cursor, min(s, end)))
        cursor = max(cursor, e)
        if cursor >= end:
            break
    if cursor < end:
        result.append((cursor, end))
    return [(s, e) for s, e in result if e > s]


class Collection:
    """Скачивание одного окна времени частями. Готовые части лежат в папке pending."""

    def __init__(self, client: Client, pending: Path, start: datetime, end: datetime, deadline: float | None = None,
                 max_age: timedelta | None = None) -> None:
        self.client, self.pending, self.start, self.end, self.deadline = client, pending, start, end, deadline
        self.done: list[tuple[datetime, datetime, Path]] = []
        self.records = self.truncated = self.planned = 0
        self.fetched_from: datetime | None = None
        pending.mkdir(parents=True, exist_ok=True)
        for part in pending.glob("*.part"):
            part.unlink(missing_ok=True)  # часть, которую прервали при записи
        for path in sorted(pending.glob("w_*.jsonl.gz")):
            info = parse_window_name(path.name)
            if (info is None or info[0] < start or info[1] > end or (max_age and now() - info[3] > max_age)
                    or any(s < info[1] and info[0] < e for s, e, _ in self.done)):
                path.unlink(missing_ok=True)
                continue
            self._add(info[0], info[1], info[2], info[3], path)
        if self.done:
            log.info("Продолжение: уже скачано частей %s, записей %s", len(self.done), self.records)

    def _add(self, start: datetime, end: datetime, records: int, fetched: datetime, path: Path) -> None:
        self.done.append((start, end, path))
        self.records += records
        self.fetched_from = min(self.fetched_from, fetched) if self.fetched_from else fetched

    def _check_time(self) -> None:
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise OutOfTime()

    def _total(self, start: datetime, end: datetime) -> int:
        self._check_time()
        payload = self.client.get({"limit": 1, "offset": 0, "modifiedFrom": fmt(start), "modifiedTo": fmt(end)})
        return int((payload.get("meta") or {}).get("total") or 0)

    def run(self) -> None:
        self.client.stop.clear()
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            try:
                self._fetch(pool, self._plan(pool))
            finally:
                self.client.stop.set()
                pool.shutdown(wait=True, cancel_futures=True)

    def _plan(self, pool: ThreadPoolExecutor) -> list[tuple[datetime, datetime, int]]:
        """Делит окна пополам, пока записей больше лимита. Число записей окон запрашивается параллельно."""
        windows, level = [], gaps(self.start, self.end, [(s, e) for s, e, _ in self.done])
        while level:
            following = []
            for (s, e), total in zip(level, list(pool.map(lambda span: self._total(*span), level))):
                if not total:
                    continue
                if total > WINDOW_LIMIT and e - s > MIN_WINDOW:
                    middle = s + (e - s) / 2
                    following += [(s, middle), (middle, e)]
                    continue
                if total > WINDOW_LIMIT:
                    self.truncated += 1
                    log.error("Окно %s–%s: %s записей, больше лимита, часть будет пропущена", fmt(s), fmt(e), total)
                windows.append((s, e, min(total, WINDOW_LIMIT)))
            level = following
        self.planned = len(self.done) + len(windows)
        log.info("К скачиванию частей %s, записей %s", len(windows), sum(w[2] for w in windows))
        return sorted(windows)

    def _fetch(self, pool: ThreadPoolExecutor, windows: list[tuple[datetime, datetime, int]]) -> None:
        """Страницы всех частей идут через общую очередь. Часть записывается, когда скачаны все её страницы."""
        def page(index: int, number: int) -> list:
            start, end, _ = windows[index]
            payload = self.client.get({"limit": PAGE_SIZE, "offset": number, "modifiedFrom": fmt(start), "modifiedTo": fmt(end)})
            return (payload.get("results") or {}).get("vacancies") or []

        left = {i: min(MAX_PAGES, -(-w[2] // PAGE_SIZE)) for i, w in enumerate(windows)}
        tasks = iter([(i, number) for i, pages in left.items() for number in range(pages)])
        buffers: dict[int, dict[int, list]] = {i: {} for i in left}
        running: dict = {}

        def submit() -> None:
            task = next(tasks, None)
            if task is not None:
                running[pool.submit(page, *task)] = task

        for _ in range(WORKERS * 2):
            submit()
        while running:
            finished, _ = wait(running, timeout=5, return_when=FIRST_COMPLETED)
            self._check_time()
            for future in finished:
                index, number = running.pop(future)
                buffers[index][number] = future.result()
                left[index] -= 1
                if left[index] == 0:
                    self._save(windows[index], buffers.pop(index))
                submit()

    def _save(self, window: tuple[datetime, datetime, int], pages: dict[int, list]) -> None:
        fetched = now()
        records = [strip_pii(item.get("vacancy", item)) for number in sorted(pages) for item in pages[number]]
        path = self.pending / window_name(window[0], window[1], len(records), fetched)
        part = path.with_name(path.name + ".part")
        with gzip.open(part, "wt", encoding="utf-8") as out:
            for vacancy in records:
                vacancy["_fetched_at"] = fmt(fetched)
                out.write(json.dumps(vacancy, ensure_ascii=False) + "\n")
        part.replace(path)
        self._add(window[0], window[1], len(records), fetched, path)
        if len(self.done) % 10 == 0 or len(self.done) == self.planned:
            log.info("Частей %s из %s, записей %s, запросов %s", len(self.done), self.planned, self.records, self.client.requests)

    def write(self, path: Path) -> None:
        """Файл сбора – части подряд, gzip это допускает. Части удаляются после переименования готового файла."""
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        with open(part, "wb") as out:
            for _, _, window in sorted(self.done):
                out.write(window.read_bytes())
        if not self.done:
            with gzip.open(part, "wb"):
                pass
        part.replace(path)
        for _, _, window in self.done:
            window.unlink(missing_ok=True)


# Состояние, журнал и блокировка

def load_state(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def journal(entry: dict) -> None:
    with (BASE_DIR / "runs.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")


class Lock:
    """Блокировка файла средствами системы. Снимается сама, когда процесс завершился или его остановили."""

    def __init__(self, path: Path) -> None:
        self.path, self.handle = path, None

    def acquire(self) -> bool:
        handle = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(handle, 1024, os.SEEK_SET)  # байт за концом файла, номер процесса остаётся доступен для чтения
                msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(handle)
            return False
        os.lseek(handle, 0, os.SEEK_SET)
        os.truncate(handle, 0)
        os.write(handle, str(os.getpid()).encode())
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle is not None:
            os.close(self.handle)
            self.handle = None


def _entry(mode: str, start: datetime, end: datetime, attempt: int) -> dict:
    return {"started_at": fmt(now()), "mode": mode, "window_from": fmt(start), "window_to": fmt(end), "attempt": attempt}


def _finish(entry: dict, status: str, began: float, collection: Collection, client: Client, requests: int,
            error: str | None = None, **extra) -> dict:
    entry.update({"finished_at": fmt(now()), "duration_sec": round(time.monotonic() - began, 1), "status": status,
                  "records": collection.records, "windows": len(collection.done), "windows_total": collection.planned,
                  "truncated_windows": collection.truncated, "requests": client.requests - requests, "error": error, **extra})
    journal(entry)
    log.info("Готово: %s", entry)
    return entry


def collect(mode: str, start: datetime, end: datetime, client: Client, deadline: float | None = None,
            max_age: timedelta | None = None, attempt: int = 1) -> dict:
    """Один сбор. Статусы: success, partial (окно больше лимита API), paused (время вышло), failed."""
    entry, began, requests = _entry(mode, start, end, attempt), time.monotonic(), client.requests
    log.info("Старт: режим=%s, окно %s — %s", mode, fmt(start), fmt(end))
    collection = Collection(client, BASE_DIR / "pending" / mode, start, end, deadline, max_age)
    try:
        collection.run()
        stamp = now()
        path = BASE_DIR / stamp.strftime("%Y-%m-%d") / f"{stamp.strftime('%Y%m%dT%H%M%SZ')}_{mode}.jsonl.gz"
        collection.write(path)
        return _finish(entry, "partial" if collection.truncated else "success", began, collection, client, requests,
                       file=str(path.relative_to(BASE_DIR)))
    except OutOfTime:
        log.info("Время запуска вышло, сбор продолжится при следующем запуске")
        return _finish(entry, "paused", began, collection, client, requests)
    except Exception as exc:  # noqa: BLE001 – скачанные части остаются, следующий запуск продолжит
        log.exception("Сбор завершился ошибкой")
        return _finish(entry, "failed", began, collection, client, requests, f"{type(exc).__name__} – {exc}")


def full_due(state: dict, moment: datetime) -> tuple[datetime, bool] | None:
    """Пора ли собирать полный срез. Возвращает его правую границу и признак продолжения начатого."""
    started = state.get("full_started")
    if started and moment - datetime.fromisoformat(started) <= FULL_MAX_AGE:
        return datetime.fromisoformat(started), True
    last = state.get("last_full")
    if not last or moment - datetime.fromisoformat(last) > FULL_EVERY or started:
        return moment, False
    return None


def run(mode: str, max_hours: float = MAX_HOURS) -> int:
    """Штатный запуск: изменения, затем полный срез, если он нужен."""
    state_path = BASE_DIR / "state.json"
    state, client = load_state(state_path), Client()
    deadline = time.monotonic() + max_hours * 3600
    code = 0
    if state.get("running"):
        # Прошлый запуск не дошёл до записи в журнал: компьютер выключили или задание остановил Планировщик
        journal({**state.pop("running"), "finished_at": fmt(now()), "status": "interrupted", "records": 0, "windows": 0,
                 "requests": 0, "error": None})

    def mark(entry: dict | None) -> None:
        state.pop("running", None)
        if entry:
            state["running"] = entry
        save_state(state_path, state)

    if mode in ("auto", "incremental"):
        previous = datetime.fromisoformat(state["watermark"]) if state.get("watermark") else None
        end = now()
        if previous is None:
            log.info("Прошлых сборов нет, нужен полный срез")
            mode = "full"
        else:
            start = previous - LATE_ARRIVAL_LOOKBACK
            mark(_entry("incremental", start, end, 1))
            result = collect("incremental", start, end, client, max_age=PENDING_MAX_AGE)
            if result["status"] in ("success", "partial"):
                state["watermark"] = end.isoformat()
            else:
                code = 1
            mark(None)
    due = full_due(state, now()) if mode != "full" else (full_due(state, now()) or (now(), False))
    if mode in ("auto", "full") and code == 0 and due:
        end, resumed = due
        if not resumed:
            for path in (BASE_DIR / "pending" / "full").glob("w_*.jsonl.gz"):
                path.unlink(missing_ok=True)
        state["full_started"] = end.isoformat()
        mark(_entry("full", FULL_START, end, 1))
        result = collect("full", FULL_START, end, client, deadline)
        if result["status"] in ("success", "partial"):
            state["last_full"] = end.isoformat()
            state.pop("full_started", None)
            if not state.get("watermark"):
                state["watermark"] = end.isoformat()
        elif result["status"] == "failed":
            code = 1
        mark(None)
    return code


def parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["incremental", "full", "auto"], default="auto",
                        help="auto: изменения, затем полный срез, если его не было 30 дней или он не закончен")
    parser.add_argument("--from", dest="date_from", type=parse_dt, help="начало окна (досборка), метка не сдвигается")
    parser.add_argument("--to", dest="date_to", type=parse_dt, help="конец окна, по умолчанию сейчас")
    parser.add_argument("--max-hours", type=float, default=MAX_HOURS,
                        help=f"через сколько часов прервать полный срез до следующего запуска (по умолчанию {MAX_HOURS:g})")
    # Прежние параметры остаются, чтобы не менять задание Планировщика. Повторы теперь идут внутри запроса
    parser.add_argument("--attempts", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--retry-pause", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()

    BASE_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(BASE_DIR / "collector.log", encoding="utf-8")]
    if sys.stdout is not None:  # pythonw работает без консоли
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)

    lock = Lock(BASE_DIR / "collector.lock")
    if not lock.acquire():
        log.info("Другой запуск ещё выполняется, выход")
        return 0
    try:
        if args.date_from or args.date_to:
            result = collect("window", args.date_from or FULL_START, args.date_to or now(), Client())
            return 0 if result["status"] in ("success", "partial") else 1
        return run(args.mode, args.max_hours)
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
