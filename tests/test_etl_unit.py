"""Конвейер без БД и сети."""
import sys
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.etl.http import HttpClient, SourceUnavailable  # noqa: E402
from dpo_monitor.etl.scheduler import missed_run, new_collector_files, parse_cron  # noqa: E402
from dpo_monitor.etl.sources.cbr_key_rate import parse_key_rate  # noqa: E402


def make_client(handler, log=None, retries=3):
    messages = log if log is not None else []
    return HttpClient(lambda level, msg: messages.append((level, msg)), retries=retries, min_interval=0,
                      backoff_start=0.01, backoff_max=0.05, transport=httpx.MockTransport(handler))


def test_retries_then_success():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, text="ok")

    log = []
    client = make_client(handler, log)
    assert client.get("https://example.test/").text == "ok"
    assert calls["n"] == 3
    assert [level for level, _ in log] == ["WARNING", "WARNING"]


def test_rate_limit_honours_retry_after():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}) if calls["n"] == 1 else httpx.Response(200)

    assert make_client(handler).get("https://example.test/").status_code == 200


def test_unavailable_after_all_retries():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(SourceUnavailable, match="после 3 попыток"):
        make_client(handler).get("https://example.test/")


def test_client_error_is_not_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(404)

    with pytest.raises(SourceUnavailable, match="HTTP 404"):
        make_client(handler).get("https://example.test/")
    assert calls["n"] == 1


def test_parse_key_rate_valid_and_rejected():
    body = """<?xml version="1.0"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>
      <KeyRateXMLResponse xmlns="http://web.cbr.ru/"><KeyRateXMLResult><KeyRate xmlns="">
        <KR><DT>2026-09-16T00:00:00+03:00</DT><Rate>14.00</Rate></KR>
        <KR><DT>2026-09-15T00:00:00+03:00</DT><Rate>abc</Rate></KR>
        <KR><DT>2026-09-14T00:00:00+03:00</DT><Rate>150</Rate></KR>
        <KR><DT>2010-01-01T00:00:00+03:00</DT><Rate>10</Rate></KR>
      </KeyRate></KeyRateXMLResult></KeyRateXMLResponse></soap:Body></soap:Envelope>"""
    records, rejected = parse_key_rate(body)
    assert [(d.isoformat(), r) for d, r in records] == [("2026-09-16", Decimal("14.00"))]
    assert len(rejected) == 3


@pytest.mark.parametrize("expression, ok", [("30 16 * * 1-5", True), ("0 */6 * * *", True),
                                             ("каждый день", False), ("61 * * * *", False), ("* * * *", False)])
def test_parse_cron(expression, ok):
    if ok:
        parse_cron(expression)
    else:
        with pytest.raises(ValueError):
            parse_cron(expression)


def test_missed_run():
    from datetime import datetime, timedelta, timezone

    msk = timezone(timedelta(hours=3))
    monthly = "0 8 5 * *"  # 5-го числа в 08:00 (Росстат)
    now = datetime(2026, 9, 18, 12, 0, tzinfo=msk)
    # последняя попытка в августе, 5 сентября программа не работала
    due = missed_run(monthly, datetime(2026, 8, 5, 8, 0, 5, tzinfo=msk), now)
    assert due is not None and (due.month, due.day, due.hour) == (9, 5, 8)
    # загрузка 5 сентября прошла
    assert missed_run(monthly, datetime(2026, 9, 5, 8, 0, 3, tzinfo=msk), now) is None
    # первую загрузку запускает инженер
    assert missed_run(monthly, None, now) is None


def test_new_collector_files(tmp_path):
    import os
    from datetime import datetime, timezone

    day = tmp_path / "2026-09-18"
    day.mkdir()
    old, fresh, imported, part = (day / n for n in ("a_incremental.jsonl.gz", "b_incremental.jsonl.gz",
                                                     "c_full.jsonl.gz", "d_incremental.jsonl.gz.part"))
    for p in (old, fresh, imported, part):
        p.write_bytes(b"x")
    since = datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)
    os.utime(old, (since.timestamp() - 3600,) * 2)
    os.utime(fresh, (since.timestamp() + 3600,) * 2)
    os.utime(imported, (since.timestamp() + 3600,) * 2)
    found = new_collector_files(tmp_path, {"c_full.jsonl.gz"}, since)
    assert [p.name for p in found] == ["b_incremental.jsonl.gz"]
    # импорта ещё не было, недописанный .part не учитывается
    assert [p.name for p in new_collector_files(tmp_path, set(), None)] == ["a_incremental.jsonl.gz", "b_incremental.jsonl.gz",
                                                                             "c_full.jsonl.gz"]


def test_marker_review_estimates():
    """Редкий слой с большим весом решает полноту."""
    from dpo_monitor.etl import marker_review

    strata = {"D_маркер": {"population": 1000, "sampled": 10}, "N_rand": {"population": 9000, "sampled": 10}}
    items = [{"vacancy_id": f"d{i}", "stratum": "D_маркер", "dpo_markers": ["маркер"], "training_markers": [],
              "label": "dpo" if i < 8 else "none"} for i in range(10)]
    items += [{"vacancy_id": f"n{i}", "stratum": "N_rand", "dpo_markers": [], "training_markers": [],
               "label": "dpo" if i == 0 else "none"} for i in range(10)]
    est = marker_review.estimate(items, strata)
    assert round(est["dpo_precision"], 4) == 0.8          # 800 из 1000 срабатываний верны
    assert round(est["dpo_recall"], 4) == round(800 / 1700, 4)  # пропуск в слое с весом 900
    assert round(est["dpo_true_share"], 4) == 0.17
    assert round(est["dpo_flagged_share"], 4) == 0.1

    markers = marker_review.marker_precision(items)
    assert markers == [{"marker": "маркер", "feature": "ДПО", "labelled": 10, "precision": 0.8}]
    kinds = [m["kind"] for m in marker_review.mistakes(items)]
    assert kinds.count("Ложное срабатывание ДПО") == 2 and kinds.count("Пропущено требование ДПО") == 1

    summary = marker_review.summary(items, strata, with_intervals=False)
    assert summary["labelled"] == 20 and summary["counted"] == 20 and summary["population"] == 10000
    assert [s["stratum"] for s in summary["strata"]] == ["D_маркер", "N_rand"]
    # «Неясно» не входит в оценки, но есть в счётчике
    unclear = items + [{"vacancy_id": "u", "stratum": "N_rand", "dpo_markers": [], "training_markers": [], "label": "unclear"}]
    assert marker_review.summary(unclear, strata, with_intervals=False)["unclear"] == 1
    assert marker_review.estimate(unclear, strata)["dpo_precision"] == est["dpo_precision"]


def test_marker_review_masks_contacts():
    text = "Звонить +7 (911) 123-45-67 или писать hr@example.com, обучение за счёт компании"
    masked = __import__("dpo_monitor.etl.marker_review", fromlist=["x"]).mask_contacts(text)
    assert "[телефон]" in masked and "[e-mail]" in masked and "911" not in masked and "example.com" not in masked


def test_collector_retries(monkeypatch, tmp_path):
    """Сбор при недоступности портала повторяется, окно отладки нет."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("collector", Path(__file__).resolve().parents[1] / "tools" / "trudvsem_collector" / "collector.py")
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)
    monkeypatch.setattr(collector, "BASE_DIR", tmp_path)
    (tmp_path / "state.json").write_text('{"last_full": "2099-01-01T00:00:00+00:00"}', encoding="utf-8")
    calls, pauses = [], []
    monkeypatch.setattr(collector.time, "sleep", lambda sec: pauses.append(sec))

    def fake_run(mode, date_from, date_to, attempt=1):
        calls.append(attempt)
        return 0 if attempt == 3 else 1

    monkeypatch.setattr(collector, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["collector.py"])
    assert collector.main() == 0 and calls == [1, 2, 3] and pauses == [1800, 1800]
    calls.clear()
    monkeypatch.setattr(sys, "argv", ["collector.py", "--from", "2026-09-01T00:00:00", "--to", "2026-09-01T01:00:00"])
    assert collector.main() == 1 and calls == [1]
