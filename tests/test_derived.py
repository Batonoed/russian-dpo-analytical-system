"""Пересчёт витрин: область по источнику, одна серия решений – один пересчёт, автоматические копии, настройки сервера."""
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.backup import auto_due, auto_expired  # noqa: E402
from dpo_monitor.db.embedded import server_options  # noqa: E402
from dpo_monitor.etl.runner import MartsRefresher, derived_plan  # noqa: E402
from dpo_monitor.etl.sources import all_sources  # noqa: E402
from dpo_monitor.text import fold_case  # noqa: E402

SOURCES = {s.code: s for s in all_sources()}
NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


def test_light_sources_do_not_touch_vacancies():
    for code in ("cbr_key_rate", "prod_calendar", "rosstat_labour"):
        assert derived_plan(SOURCES[code], changed=True, behind=False) == ("light", True), code


def test_heavy_sources_check_only_their_data():
    assert derived_plan(SOURCES["trudvsem_vacancies"], changed=True, behind=False) == ("vacancies", False)
    assert derived_plan(SOURCES["minobr_1pk"], changed=True, behind=False) == ("pk", False)
    # Вакантные места Росстата входят в обеспеченность, отдельных тяжёлых проверок у них нет
    assert derived_plan(SOURCES["rosstat_vacant"], changed=True, behind=False) == ("light", False)


def test_unchanged_load_is_light_except_vacancies():
    assert derived_plan(SOURCES["minobr_1pk"], changed=False, behind=False) == ("light", True)
    assert derived_plan(SOURCES["trudvsem_vacancies"], changed=False, behind=False) == ("vacancies", False)


def test_missed_refresh_recalculates_everything():
    assert derived_plan(SOURCES["cbr_key_rate"], changed=False, behind=True) == ("all", False)


class Quick(MartsRefresher):
    DELAY = 0.2


def wait_for(condition, seconds=5.0):
    until = time.monotonic() + seconds
    while not condition() and time.monotonic() < until:
        time.sleep(0.01)
    return condition()


def test_series_of_decisions_is_one_refresh():
    done = []
    refresher = Quick(lambda: done.append(1))
    for _ in range(5):
        refresher.request()
        time.sleep(0.02)
    assert refresher.pending and wait_for(lambda: not refresher.pending)
    assert done == [1]


def test_decision_during_refresh_is_not_lost():
    started, release, done = threading.Event(), threading.Event(), []

    def refresh():
        done.append(1)
        started.set()
        release.wait(5)

    refresher = Quick(refresh)
    refresher.request()
    assert started.wait(5)
    refresher.request()
    release.set()
    assert wait_for(lambda: not refresher.pending) and done == [1, 1]


def test_failed_refresh_does_not_stop_next():
    calls = []

    def refresh():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("база занята")

    refresher = Quick(refresh)
    refresher.request()
    assert wait_for(lambda: not refresher.pending)
    refresher.request()
    assert wait_for(lambda: len(calls) == 2 and not refresher.pending)


def copy(days_ago, auto=False):
    return {"name": f"{'auto' if auto else 'manual'}-{days_ago}", "created_at": NOW - timedelta(days=days_ago), "auto": auto, "size": 1}


def test_auto_backup_due():
    settings = {"enabled": True, "every_days": 7, "keep": 3}
    assert auto_due(settings, [], NOW)
    assert auto_due(settings, [copy(8, True), copy(20)], NOW)
    assert not auto_due(settings, [copy(8, True), copy(2)], NOW)  # недавняя ручная копия отодвигает срок
    assert not auto_due(settings | {"enabled": False}, [], NOW)


def test_rotation_keeps_manual_copies():
    items = [copy(1, True), copy(8, True), copy(15, True), copy(22, True), copy(2), copy(300)]
    assert auto_expired(items, 3) == ["auto-22"]
    assert auto_expired(items, 1) == ["auto-8", "auto-15", "auto-22"]
    assert auto_expired([copy(2), copy(300)], 1) == []


def test_server_options_follow_memory():
    small, large = server_options(4 * 1024 ** 3), server_options(64 * 1024 ** 3)
    assert "shared_buffers=256MB" in small and "shared_buffers=512MB" in large
    assert "shared_buffers=128MB" in server_options(1024 ** 3)
    assert all("=" in option and " " not in option for option in small)


def test_server_starts_with_defaults_when_memory_is_short(monkeypatch, tmp_path):
    from dpo_monitor.db import embedded

    monkeypatch.setenv("DPO_HOME", str(tmp_path))
    server, calls = embedded.EmbeddedPostgres(55999), []
    monkeypatch.setattr(server, "prepare_binaries", lambda: None)
    monkeypatch.setattr(server, "init_cluster", lambda: None)
    monkeypatch.setattr(server, "is_running", lambda: False)

    def start(options):
        calls.append(options)
        if options:
            raise embedded.EmbeddedPostgresError("не хватило памяти")

    monkeypatch.setattr(server, "_start_server", start)
    server.start()
    assert len(calls) == 2 and calls[0] and calls[1] == []


def test_fold_case():
    assert fold_case("Учёт ВРАЧЕЙ ABC") == "учет врачей abc"


def test_collector_directory_hint_is_not_hardcoded():
    # Путь с компьютера разработчика не должен попадать в интерфейс
    script = Path(__file__).resolve().parents[1] / "frontend" / "etl.js"
    assert "User Data" not in script.read_text(encoding="utf-8")
