"""Внешний сборщик вакансий на поддельном портале: продолжение после обрыва, порядок сборов, блокировка."""
import gzip
import importlib.util
import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


class Portal:
    """API портала: вакансии по времени изменения, страницы по 100 записей."""

    def __init__(self, count: int, until: datetime, days: float) -> None:
        step = timedelta(days=days) / count
        self.items = [(until - step * (count - i), f"v{i}") for i in range(count)]
        self.calls = 0
        self.fail_after = None

    def load(self, url: str) -> dict:
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise urllib.error.URLError("getaddrinfo failed")
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        start, end = (datetime.strptime(q[k], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) for k in ("modifiedFrom", "modifiedTo"))
        found = [(t, vid) for t, vid in self.items if start <= t <= end]
        if not found:
            return {"status": "404"}
        offset, limit = int(q["offset"]) * int(q["limit"]), int(q["limit"])
        return {"status": "200", "meta": {"total": len(found)}, "results": {"vacancies": [
            {"vacancy": {"id": vid, "date_modify": t.strftime("%Y-%m-%dT%H:%M:%S+0000"), "contact_person": "Иванова",
                         "company": {"name": "ООО", "phone": "1", "email": "a@b"}}} for t, vid in found[offset:offset + limit]]}}


@pytest.fixture
def tool(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("collector_tool", ROOT / "tools/trudvsem_collector/collector.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(module, "PAUSE_BETWEEN_REQUESTS", 0)
    monkeypatch.setattr(module, "OUTAGE_LIMIT", 0.0)  # сбой сети завершает сбор сразу
    monkeypatch.setattr(module, "WORKERS", 1)         # порядок страниц предсказуем
    return module


def connect(module, monkeypatch, portal):
    monkeypatch.setattr(module.Client, "_load", lambda self, url: portal.load(url))


def saved(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as source:
        return [json.loads(line) for line in source]


def runs(path: Path) -> list[tuple]:
    return [(r["mode"], r["status"]) for r in map(json.loads, (path / "runs.jsonl").read_text(encoding="utf-8").splitlines())]


def state(path: Path) -> dict:
    return json.loads((path / "state.json").read_text(encoding="utf-8"))


def prepare(path: Path, **values) -> None:
    (path / "state.json").write_text(json.dumps({k: v.isoformat() for k, v in values.items()}), encoding="utf-8")


def test_collects_everything_without_personal_data(tool, tmp_path, monkeypatch):
    end = datetime.now(UTC)
    portal = Portal(23456, end, 3)
    connect(tool, monkeypatch, portal)
    result = tool.collect("window", end - timedelta(days=4), end, tool.Client())
    records = saved(tmp_path / result["file"])
    assert result["status"] == "success" and {r["id"] for r in records} == {vid for _, vid in portal.items}
    assert "contact_person" not in records[0] and records[0]["company"] == {"name": "ООО"} and records[0]["_fetched_at"]
    assert not list((tmp_path / "pending" / "window").glob("w_*"))


def test_interrupted_collection_continues(tool, tmp_path, monkeypatch):
    end = datetime.now(UTC)
    portal = Portal(30000, end, 3)
    connect(tool, monkeypatch, portal)
    start = end - timedelta(days=4)
    portal.fail_after = 150
    first = tool.collect("window", start, end, tool.Client())
    assert first["status"] == "failed" and first["windows"] >= 1
    portal.fail_after, before = None, portal.calls
    second = tool.collect("window", start, end, tool.Client())
    assert second["status"] == "success" and portal.calls - before < 300  # скачанные части не запрашиваются
    assert {r["id"] for r in saved(tmp_path / second["file"])} == {vid for _, vid in portal.items}


def test_changes_are_saved_even_if_full_snapshot_fails(tool, tmp_path, monkeypatch):
    # 20-24.12.2026 просроченный полный срез срывался каждый день, и новые вакансии не сохранялись
    now = datetime.now(UTC)
    portal = Portal(12000, now, 40)
    connect(tool, monkeypatch, portal)
    prepare(tmp_path, watermark=now - timedelta(days=1), last_full=now - timedelta(days=31))
    client_calls = []
    original = portal.load

    def load(url):
        client_calls.append(url)
        if "2010-01-01" in url:
            raise urllib.error.URLError("timed out")
        return original(url)

    portal.load = load
    assert tool.run("auto") == 1
    assert runs(tmp_path) == [("incremental", "success"), ("full", "failed")]
    after = state(tmp_path)
    assert datetime.fromisoformat(after["watermark"]) > now - timedelta(minutes=1) and "running" not in after
    assert len(list(tmp_path.rglob("*_incremental.jsonl.gz"))) == 1


def test_full_snapshot_pauses_and_continues_next_day(tool, tmp_path, monkeypatch):
    now = datetime.now(UTC)
    portal = Portal(25000, now - timedelta(minutes=5), 300)
    connect(tool, monkeypatch, portal)
    prepare(tmp_path, watermark=now - timedelta(hours=1), last_full=now - timedelta(days=31))
    clock = iter([0.0] * 5)
    real = tool.time.monotonic
    # Время выходит, когда скачана первая часть среза
    monkeypatch.setattr(tool.Collection, "_check_time", lambda self: (_ for _ in ()).throw(tool.OutOfTime())
                        if self.deadline is not None and self.done and next(clock, None) is None else None)
    assert tool.run("auto", max_hours=1) == 0
    assert runs(tmp_path)[-1] == ("full", "paused")
    border = state(tmp_path)["full_started"]
    monkeypatch.setattr(tool.Collection, "_check_time", lambda self: None)
    assert tool.run("auto") == 0
    assert runs(tmp_path)[-1] == ("full", "success") and real() > 0
    after = state(tmp_path)
    assert after["last_full"] == border and "full_started" not in after
    files = list(tmp_path.rglob("*_full.jsonl.gz"))
    assert len(files) == 1 and {r["id"] for r in saved(files[0])} == {vid for _, vid in portal.items}
    # Следующий срез только через месяц
    assert tool.full_due(after, datetime.now(UTC)) is None


def test_stale_parts_of_changes_are_downloaded_again(tool, tmp_path):
    end = datetime.now(UTC)
    folder = tmp_path / "pending" / "incremental"
    folder.mkdir(parents=True)
    start = end - timedelta(days=5)
    for hours in (30, 2):
        name = tool.window_name(start, start + timedelta(hours=1), 1, end - timedelta(hours=hours))
        (folder / name).write_bytes(gzip.compress(b"{}\n"))
        start += timedelta(hours=1)
    collection = tool.Collection(tool.Client(), folder, end - timedelta(days=6), end, max_age=tool.PENDING_MAX_AGE)
    assert collection.records == 1 and len(list(folder.glob("w_*"))) == 1


def test_stopped_run_gets_into_journal(tool, tmp_path, monkeypatch):
    now = datetime.now(UTC)
    connect(tool, monkeypatch, Portal(50, now, 1))
    prepare(tmp_path, watermark=now - timedelta(hours=3), last_full=now - timedelta(days=3))
    content = state(tmp_path) | {"running": {"started_at": "2026-12-23T12:00:00Z", "mode": "incremental"}}
    (tmp_path / "state.json").write_text(json.dumps(content), encoding="utf-8")
    assert tool.run("auto") == 0
    assert runs(tmp_path) == [("incremental", "interrupted"), ("incremental", "success")]


def test_request_is_repeated_until_portal_answers(tool, monkeypatch):
    monkeypatch.setattr(tool, "OUTAGE_LIMIT", 600.0)
    client, waits, answers = tool.Client(), [], [urllib.error.URLError("getaddrinfo failed"), TimeoutError("timed out"), {"status": "200"}]

    def load(self, url):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(tool.Client, "_load", load)
    monkeypatch.setattr(client.stop, "wait", lambda delay: waits.append(delay) or False)
    assert client.get({}) == {"status": "200"} and waits == [2.0, 4.0]
    # Сбор остановлен – ожидание прерывается
    answers[:] = [TimeoutError("timed out")]
    monkeypatch.setattr(client.stop, "wait", lambda delay: True)
    with pytest.raises(tool.OutOfTime):
        client.get({})


def test_only_one_run_at_a_time(tool, tmp_path):
    first, second = tool.Lock(tmp_path / "collector.lock"), tool.Lock(tmp_path / "collector.lock")
    assert first.acquire() and not second.acquire()
    first.release()
    assert second.acquire()
    second.release()
