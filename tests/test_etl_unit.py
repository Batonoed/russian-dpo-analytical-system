"""Конвейер без БД и сети."""
import importlib.util
import json
import os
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


@pytest.mark.parametrize("field, days", [("1-5", "пн вт ср чт пт"), ("0", "вс"), ("7", "вс"), ("1", "пн"), ("6", "сб"),
                                         ("1,3,5", "пн ср пт"), ("5-7", "пт сб вс"), ("mon-fri", "пн вт ср чт пт")])
def test_cron_weekdays_start_with_sunday(field, days):
    """APScheduler нумерует дни с понедельника, и «по будням» срабатывало со вторника по субботу."""
    from datetime import datetime, timedelta

    trigger = parse_cron(f"0 5 * * {field}")
    monday = datetime(2026, 12, 21, tzinfo=trigger.timezone)
    fired = [("пн", "вт", "ср", "чт", "пт", "сб", "вс")[d] for d in range(7)
             if (trigger.get_next_fire_time(None, monday + timedelta(days=d)) - monday).days == d]
    assert " ".join(fired) == days


@pytest.mark.parametrize("field", ["8", "5-1", "1-9", "1-5/0"])
def test_cron_wrong_weekday(field):
    with pytest.raises(ValueError):
        parse_cron(f"0 5 * * {field}")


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
    # Части незаконченного сбора сборщик ещё соберёт в один файл и удалит
    pending = tmp_path / "pending" / "full"
    pending.mkdir(parents=True)
    (pending / "w_20260918T000000000000_20260918T120000000000_5_20260918T130000000000.jsonl.gz").write_bytes(b"x")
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


@pytest.mark.skipif(os.name != "nt", reason="занятый байт нельзя прочитать только в Windows")
def test_dashboard_sees_running_collection(tmp_path):
    from datetime import datetime, timedelta, timezone

    from dpo_monitor.etl.scheduler import collector_running

    spec = importlib.util.spec_from_file_location("collector_tool", Path(__file__).resolve().parents[1] / "tools/trudvsem_collector/collector.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    now = datetime.now(timezone.utc)
    assert collector_running(tmp_path, now) is None  # сборщик ещё не запускался
    lock = tool.Lock(tmp_path / "collector.lock")
    assert lock.acquire()
    try:
        assert collector_running(tmp_path, now) is None  # state.json ещё нет
        content = {"running": {"started_at": tool.fmt(now - timedelta(minutes=5)), "mode": "full"}}
        (tmp_path / "state.json").write_text(json.dumps(content), encoding="utf-8")
        parts = tmp_path / "pending" / "full"
        parts.mkdir(parents=True)
        for hours, records in ((3, 40), (2, 2)):
            start = now - timedelta(hours=hours)
            (parts / tool.window_name(start, start + timedelta(hours=1), records, now)).write_bytes(b"")
        seen = collector_running(tmp_path, now)
        assert (seen["mode"], seen["status"], seen["records"], seen["windows"]) == ("full", "running", 42, 2)
        assert 299 <= seen["duration_sec"] <= 301
    finally:
        lock.release()
    assert collector_running(tmp_path, now) is None  # запись осталась, но сборщик уже не работает


def test_collector_notice():
    from datetime import datetime, timezone

    from dpo_monitor.etl.scheduler import collector_notice
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)

    def run(day, mode, status, **extra):
        return {"started_at": f"2026-12-{day:02d}T12:00:00Z", "finished_at": f"2026-12-{day:02d}T14:00:00Z", "mode": mode,
                "status": status, **extra}

    assert collector_notice([], now) is None
    assert collector_notice([run(24, "incremental", "success"), run(24, "full", "paused")], now) is None
    failed = collector_notice([run(24, "incremental", "success"), run(25, "incremental", "failed", error="timed out")], now)
    assert failed["level"] == "warning" and "timed out" in failed["text"]
    # Полный срез срывался пять дней, изменения не собирались
    silent = collector_notice([run(19, "incremental", "success")] + [run(d, "full", "failed", error="x") for d in range(20, 25)], now)
    assert silent["level"] == "error" and "с 19.12.2026 17:00 МСК" in silent["text"]
    assert collector_notice([run(24, "full", "failed", error="x")], now)["text"].startswith("Новые вакансии не собирались ни разу")


def test_schedule_uses_system_clock(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from dpo_monitor.etl import scheduler
    # База поясов считает Астану и Бишкек UTC+5, Windows – UTC+6. Запуск в 16:30 приходился на 17:30
    monkeypatch.setattr(scheduler, "get_localzone", lambda: timezone(timedelta(hours=-11)))
    here = datetime.now().astimezone().utcoffset()
    assert datetime.now(scheduler.system_timezone()).utcoffset() == here
    due = parse_cron("30 16 * * *").get_next_fire_time(None, datetime.now(timezone.utc))
    assert (due.astimezone().hour, due.astimezone().minute) == (16, 30)


@pytest.mark.parametrize("params, ok", [
    ({}, True),
    ({"years": [2019, 2025]}, True),
    ({"years": [2024], "force": True}, True),
    ({"reparse": True, "years": [2025]}, True),
    ({"years": [2013]}, False),
    ({"years": [2014, 2018]}, True),
    ({"years": [2100]}, False),
    ({"years": []}, False),
    ({"years": 2024}, False),
    ({"years": ["2024"]}, False),
    ({"years": [True]}, False),
    ({"force": "да"}, False),
    ({"yers": [2024]}, False),
])
def test_pk_params_validation(params, ok):
    from dpo_monitor.etl.base import RunParamsError
    from dpo_monitor.etl.sources.minobr_1pk import Minobr1PkSource

    if ok:
        Minobr1PkSource().validate_params(params)
    else:
        with pytest.raises(RunParamsError):
            Minobr1PkSource().validate_params(params)


def test_pk_missing_year_is_error(monkeypatch):
    """Свода за год нет на сайте – загрузка завершается ошибкой со списком доступных лет, ничего не скачивая."""
    from types import SimpleNamespace

    from dpo_monitor.etl.base import RunParamsError
    from dpo_monitor.etl.sources.minobr_1pk import Minobr1PkSource

    page = "".join(f'<a href="/upload/{y}/svod.zip">Своды 1-ПК за {y} год</a>' for y in range(2014, 2026))
    requested = []
    ctx = SimpleNamespace(params={"years": [2026]}, derived_changed=False, info=lambda m: None, warning=lambda m: None,
                          http=SimpleNamespace(get=lambda url: requested.append(url) or SimpleNamespace(text=page)))
    source = Minobr1PkSource()
    monkeypatch.setattr(source, "_backfill_cells", lambda ctx: False)
    with pytest.raises(RunParamsError, match="за 2026 год на сайте Минобрнауки нет.*2014–2025"):
        source.run(ctx)
    assert len(requested) == 1  # только страница со ссылками, архивы не скачивались


MAINTENANCE_PAGE = ("<!DOCTYPE html><html><head><title>Министерство Науки и высшего Образования</title></head><body>"
                    "<h2 style=\"font-size: 16px\">\n  Ведутся технические работы.&nbsp;Приносим извинения.\n</h2></body></html>")


def maintenance_handler(request):
    """Каталог файлов на техработах – переадресация на заглушку, как у Минобрнауки 03.11.2026."""
    if request.url.host == "noaccess.example.test":
        return httpx.Response(200, text=MAINTENANCE_PAGE, headers={"Content-Type": "text/html; charset=UTF-8"})
    return httpx.Response(302, headers={"Location": "https://noaccess.example.test/maintenance/"})


def test_not_a_file_detects_page_instead_of_archive():
    from dpo_monitor.etl.http import not_a_file

    def ok(content, name):
        return not_a_file(httpx.Response(200, content=content, headers={"Content-Type": "text/html"}), name)

    assert ok(b"PK\x03\x04rest", "Своды 1-ПК 2025.zip") is None  # формат по байтам, а не по Content-Type
    assert ok(b"PK\x03\x04rest", "2014.xlsx") is None
    assert ok(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", "2015.xls") is None
    assert ok(b"Rar!\x1a\x07\x00", "1-PK_za_2018.rar") is None
    assert ok(b"", "svod.zip") == "вместо файла «svod.zip» сайт вернул пустой ответ (Content-Type text/html)"
    assert "первые байты 52 61 72 21" in ok(b"Rar!\x1a\x07\x00", "svod.zip")

    response = make_client(maintenance_handler).get("https://example.test/upload/svod.zip")
    problem = not_a_file(response, "svod.zip")
    assert problem == ("вместо файла «svod.zip» сайт вернул страницу HTML (переадресация на "
                       "https://noaccess.example.test/maintenance/, Content-Type text/html, "
                       "«Ведутся технические работы. Приносим извинения.»)")


def test_pk_page_instead_of_archive_is_not_stored(monkeypatch, tmp_path):
    """Заглушка вместо архива – понятная ошибка источника, в файлы источника ничего не пишется."""
    from types import SimpleNamespace

    from dpo_monitor import paths
    from dpo_monitor.etl.sources.minobr_1pk import Minobr1PkSource

    monkeypatch.setattr(paths, "runtime_root", lambda: tmp_path)
    source = Minobr1PkSource()
    monkeypatch.setattr(source, "_process_archive", lambda *a, **k: pytest.fail("заглушка ушла в разбор архива"))
    ctx = SimpleNamespace(http=make_client(maintenance_handler), info=lambda m: None)
    ctx.run_id = 1
    # Переадресация на noaccess.* – ограничение доступа (так Минобрнауки отвечает на запросы не из России)
    with pytest.raises(SourceUnavailable, match=r"^2025 – сайт Минобрнауки вместо файла .*"
                                                r"переадресация на https://noaccess\.example\.test/maintenance/") as error:
        source._load_year(ctx, 2025, "https://example.test/upload/2026/04/Своды 1-ПК 2025.zip", force=False)
    assert error.value.kind == "blocked"
    assert not any(tmp_path.iterdir())


def test_transfer_meter_counts_file_size_and_rolls_back_broken_response():
    from dpo_monitor.etl.base import TransferProgress

    body = b"x" * 5000
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if request.url.path == "/file" and calls["n"] == 1:
            raise httpx.ReadError("обрыв")
        return httpx.Response(200, content=body if request.url.path == "/file" else b"page",
                              headers={"Content-Length": str(len(body) if request.url.path == "/file" else 4)})

    progress = TransferProgress()
    client = HttpClient(lambda level, msg: None, retries=3, min_interval=0, backoff_start=0.01, backoff_max=0.05,
                        transport=httpx.MockTransport(handler), meter=progress)
    client.get("https://example.test/page")
    assert client.get("https://example.test/file", expect_size=True).content == body
    assert progress.received_bytes == 5004 and progress.total == 5004  # страница входит в объём после скачивания
    assert progress.average_speed() is None or progress.average_speed() > 0  # таймер Windows грубее 1 мс
    progress.estimate_total(9000)
    progress.finish()
    assert progress.total == 5004 and not progress.estimated  # оценка заменяется фактическим объёмом


def test_trudvsem_window_names_and_gaps():
    from datetime import datetime, timedelta, timezone

    from dpo_monitor.etl.sources.trudvsem import gaps, human_size, parse_window_name, window_name

    t0 = datetime(2026, 9, 27, 10, 40, 3, tzinfo=timezone.utc)
    middle = t0 + timedelta(hours=1, microseconds=500)
    name = window_name(t0, middle, 812, t0 + timedelta(days=1))
    assert ":" not in name and parse_window_name(name) == (t0, middle, 812, t0 + timedelta(days=1))
    assert parse_window_name("run44_incremental.jsonl.gz") is None
    end = t0 + timedelta(hours=10)
    covered = [(t0 + timedelta(hours=2), t0 + timedelta(hours=3)), (t0, t0 + timedelta(hours=1))]
    assert gaps(t0, end, covered) == [(t0 + timedelta(hours=1), t0 + timedelta(hours=2)), (t0 + timedelta(hours=3), end)]
    assert gaps(t0, end, [(t0, end)]) == []
    assert human_size(512) == "512 Б" and human_size(46.5 * 1048576) == "46.5 МБ"


def test_trudvsem_collect_resumes_from_saved_windows(tmp_path):
    """Окна, скачанные до перезапуска, повторно не запрашиваются. Страницы окна пишутся по порядку."""
    import gzip
    import json
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from urllib.parse import parse_qs

    from dpo_monitor.etl.base import TransferProgress
    from dpo_monitor.etl.sources import trudvsem

    t0 = datetime(2026, 9, 27, tzinfo=timezone.utc)
    end = t0 + timedelta(hours=4)
    pending = tmp_path / "pending"
    pending.mkdir()
    old = pending / trudvsem.window_name(t0, t0 + timedelta(hours=2), 1, t0)
    with gzip.open(old, "wt", encoding="utf-8") as f:
        f.write(json.dumps({"id": "old"}) + "\n")
    requested = []

    def handler(request):
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        requested.append((q["modifiedFrom"], q["limit"], q["offset"]))
        if q["limit"] == "1":
            return httpx.Response(200, json={"meta": {"total": 150}})
        page = int(q["offset"])
        return httpx.Response(200, json={"results": {"vacancies": [{"vacancy": {"id": f"p{page}-{i}"}} for i in range(100 if page == 0 else 50)]}})

    progress = TransferProgress()
    ctx = SimpleNamespace(http=HttpClient(lambda level, msg: None, min_interval=0, transport=httpx.MockTransport(handler), meter=progress),
                          progress=progress, info=lambda m: None)
    stats = {"records": 0, "truncated": 0, "windows": 0, "fetched_from": end}
    files = trudvsem.TrudvsemSource()._collect(ctx, t0, end, pending, stats)
    assert {r[0] for r in requested} == {"2026-09-27T02:00:00Z"}  # только непокрытая часть окна
    assert files[0] == old and len(files) == 2 and stats["records"] == 151 and stats["fetched_from"] == t0
    with gzip.open(files[1], "rt", encoding="utf-8") as f:
        ids = [json.loads(line)["id"] for line in f]
    assert ids[0] == "p0-0" and ids[100] == "p1-0" and len(ids) == 150
    assert progress.total is not None and progress.estimated


def test_transfer_progress_counts_local_files():
    from dpo_monitor.etl.base import TransferProgress

    progress = TransferProgress()
    progress.local(1500)
    progress.local(500)
    progress.finish()
    assert progress.received_bytes == progress.total == 2000 and not progress.estimated
    assert progress.average_speed() > 0  # без сетевых запросов – объём за время загрузки


def test_transfer_progress_known_file_sizes():
    """Полный объём известен заранее, служебные запросы до этого в загруженное не входят."""
    from dpo_monitor.etl.base import TransferProgress

    progress = TransferProgress()
    progress.received(700)  # страница со ссылками
    progress.begin_files(5000)
    progress.expected(5000)  # Content-Length при скачивании не удваивает объём
    progress.received(2000)
    assert (progress.received_bytes, progress.total) == (2000, 5000)
    progress.received(3000)
    progress.finish()
    assert progress.received_bytes == progress.total == 5000


def test_retry_due():
    from datetime import datetime, timedelta, timezone

    from dpo_monitor.etl.scheduler import retry_due

    now = datetime(2026, 11, 11, 18, 0, tzinfo=timezone.utc)

    def run(status, trigger="schedule", hours_ago=7):
        return {"status": status, "trigger_type": trigger, "finished_at": now - timedelta(hours=hours_ago)}

    assert retry_due([run("failed"), run("success")], now, 6, 3) == (now - timedelta(hours=1), 1)
    # шесть часов ещё не прошли
    assert retry_due([run("failed", hours_ago=2)], now, 6, 3) is None
    # третий повтор подряд ещё разрешён, четвёртый уже нет
    assert retry_due([run("failed")] * 3 + [run("success")], now, 6, 3)[1] == 3
    assert retry_due([run("failed")] * 4, now, 6, 3) is None
    # ошибку ручной загрузки инженер видит сам, успешные и идущие загрузки не повторяются
    assert retry_due([run("failed", "manual")], now, 6, 3) is None
    assert retry_due([run("success")], now, 6, 3) is None
    assert retry_due([run("running")], now, 6, 3) is None
    assert retry_due([], now, 6, 3) is None


def test_rosstat_names_match_renamed_files():
    from dpo_monitor.etl.sources.rosstat_labour import candidate_urls, file_key, name_variants

    assert file_key("trud_2_15-72.xlsx") == file_key("trud-2_15-72.xlsx")
    assert file_key("trud_2_15-72.xlsx") != file_key("trud-2_15-s.xlsx")
    assert name_variants("trud_2_15-72.xlsx") == ["trud_2_15-72.xlsx", "trud-2_15-72.xlsx"]
    links = {file_key("trud-2_15-72.xlsx"): "https://rosstat.gov.ru/storage/mediabank/trud-2_15-72.xlsx"}
    assert candidate_urls("trud_2_15-72.xlsx", links) == [
        "https://rosstat.gov.ru/storage/mediabank/trud-2_15-72.xlsx",
        "https://rosstat.gov.ru/storage/mediabank/trud_2_15-72.xlsx"]


def test_rosstat_download_falls_back_and_explains_missing_book():
    from types import SimpleNamespace

    from dpo_monitor.etl.sources.rosstat_labour import RosstatLabourSource

    book = b"PK\x03\x04" + b"0" * 100

    def handler(request):
        return httpx.Response(200, content=book) if request.url.path.endswith("/trud-2_15-72.xlsx") else httpx.Response(404)

    messages = []
    ctx = SimpleNamespace(http=make_client(handler), info=messages.append)
    urls = ["https://example.test/storage/mediabank/trud_2_15-72.xlsx",
            "https://example.test/storage/mediabank/trud-2_15-72.xlsx"]
    assert RosstatLabourSource()._download(ctx, "trud_2_15-72.xlsx", urls) == (urls[1], book)
    assert messages == ["trud_2_15-72.xlsx – на сайте книга называется trud-2_15-72.xlsx"]

    with pytest.raises(SourceUnavailable, match=r"^trud_3_15-72\.xlsx – книги нет на сайте Росстата") as exc:
        RosstatLabourSource()._download(ctx, "trud_3_15-72.xlsx", ["https://example.test/a.xlsx", "https://example.test/b.xlsx"])
    assert exc.value.status == 404


def test_rosstat_one_missing_book_does_not_stop_others(monkeypatch):
    from contextlib import contextmanager
    from datetime import date
    from types import SimpleNamespace

    from dpo_monitor.etl.sources import rosstat_labour

    class Conn:
        def execute(self, sql, *args):
            rows = [{"code": "employed_3m", "source_file": "trud_2_15-72.xlsx"},
                    {"code": "unemployed_3m", "source_file": "trud_3_15-72.xlsx"}]
            return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: {"p": date(2026, 7, 1)})

    @contextmanager
    def connection(role):
        yield Conn()

    monkeypatch.setattr(rosstat_labour, "connection", connection)
    source = rosstat_labour.RosstatLabourSource()
    monkeypatch.setattr(source, "_page_links", lambda ctx: {})
    loaded = []

    def load_file(ctx, file_name, indicators, urls, force):
        if file_name.startswith("trud_2"):
            raise SourceUnavailable(f"{file_name} – книги нет на сайте Росстата", status=404)
        loaded.append(file_name)

    monkeypatch.setattr(source, "_load_file", load_file)
    warnings = []
    ctx = SimpleNamespace(use_ca_bundle=lambda path: None, params={}, warning=warnings.append)
    with pytest.raises(SourceUnavailable, match=r"^Не загружены книги trud_2_15-72\.xlsx.*есть по 07\.2026"):
        source.run(ctx)
    assert loaded == ["trud_3_15-72.xlsx"]
    assert warnings == ["trud_2_15-72.xlsx – книги нет на сайте Росстата"]


def test_failure_kinds():
    import zipfile

    import psycopg

    from dpo_monitor.etl.failures import classify
    from dpo_monitor.etl.http import problem_kind

    assert SourceUnavailable("x", status=404).kind == "missing"
    assert SourceUnavailable("x", status=503).kind == "unavailable"
    assert SourceUnavailable("x").kind == "unavailable"
    assert SourceUnavailable("x", kind="certificate").kind == "certificate"
    assert problem_kind(httpx.Response(200, content=b"\xef\xbb\xbf  <!DOCTYPE html><html>")) == "maintenance"
    assert problem_kind(httpx.Response(200, content=b"%PDF-1.7")) == "format"
    assert classify(zipfile.BadZipFile("File is not a zip file")) == "format"
    assert classify(KeyError("Лист 3")) == "format"
    assert classify(psycopg.OperationalError("connection lost")) == "internal"
    assert classify(RuntimeError("?")) == "internal"


def test_failure_retry_plan_and_message():
    from datetime import datetime, timedelta, timezone

    from dpo_monitor.etl.failures import engineer_message, retry_plan

    finished = datetime(2026, 11, 11, 8, 26, tzinfo=timezone.utc)

    def run(status="failed", trigger="schedule", kind="missing"):
        return {"status": status, "trigger_type": trigger, "finished_at": finished, "error_kind": kind}

    plan = retry_plan([run(), run("success", kind=None)], 6, 3)
    assert plan == {"mode": "retry", "at": finished + timedelta(hours=6), "attempt": 1, "max": 3}
    assert engineer_message("missing", plan) == (
        "Файл не найден. Файл не опубликован или перенесён. Система повторит загрузку 11.11.2026 17:26 МСК.")
    assert retry_plan([run()] * 4, 6, 3) == {"mode": "exhausted"}
    assert retry_plan([run(kind="format")], 6, 3) == {"mode": "no_retry"}
    assert retry_plan([run(trigger="manual")], 6, 3) == {"mode": "manual"}
    assert retry_plan([run("success")], 6, 3) is None
    # без повтора – действие для инженера, три короткие фразы
    assert engineer_message("format", {"mode": "no_retry"}) == (
        "Файл не разобран. Изменился формат файла. Сообщите разработчику номер запуска.")
    # запуски до появления вида сбоя повторяются как раньше
    assert retry_plan([run(kind=None)], 6, 3)["mode"] == "retry"


def test_failure_kind_of_old_runs():
    from dpo_monitor.etl.failures import kind_of

    def old(message):
        return {"status": "failed", "error_kind": None, "error_message": message}

    assert kind_of(old("https://rosstat.gov.ru/storage/mediabank/trud_2_15-72.xlsx – HTTP 404")) == "missing"
    assert kind_of(old("2025 – вместо файла «Своды 1-ПК 2025.zip» сайт вернул страницу HTML")) == "maintenance"
    assert kind_of(old("Источник недоступен после 5 попыток. ConnectTimeout – timed out")) == "unavailable"
    assert kind_of(old("BadZipFile – File is not a zip file")) == "format"
    assert kind_of(old("Не загружены книги trud_2_15-72.xlsx, подробности в журнале выше")) == "missing"
    assert kind_of(old("Сбой исполнителя загрузок")) == "internal"
    assert kind_of({"status": "failed", "error_kind": "params", "error_message": "missing"}) == "params"
    assert kind_of({"status": "success", "error_kind": None, "error_message": None}) is None


def test_checkpoint_saves_counters_in_data_transaction():
    """Счётчики загрузки частями пишутся тем же соединением, что и данные, – откат части откатывает и их."""
    from dpo_monitor.etl.base import RunContext

    class Conn:
        def __init__(self):
            self.calls = []

        def execute(self, query, args=None):
            self.calls.append((" ".join(query.split()), args))

    ctx = RunContext(run_id=7, source_code="trudvsem_vacancies", params={})
    ctx.stats.received, ctx.stats.inserted, ctx.stats.updated, ctx.stats.unchanged = 100, 60, 30, 10
    conn = Conn()
    assert not ctx.checkpointed
    ctx.checkpoint(conn)
    assert ctx.checkpointed
    (query, args), = conn.calls
    assert query.startswith("update meta.load_runs set records_received")
    assert args == (100, 60, 30, 10, 0, 7)
