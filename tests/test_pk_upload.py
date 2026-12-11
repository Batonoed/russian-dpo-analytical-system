"""Сбой «данные не доступны» и загрузка свода 1-ПК из файла."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor import paths  # noqa: E402
from dpo_monitor.etl.base import RunParamsError  # noqa: E402
from dpo_monitor.etl.failures import KINDS, engineer_message, kind_of, retry_plan  # noqa: E402
from dpo_monitor.etl.http import not_a_file, problem_kind  # noqa: E402
from dpo_monitor.etl.scheduler import upload_year  # noqa: E402
from dpo_monitor.etl.sources.minobr_1pk import Minobr1PkSource, check_year, expected_types, upload_path  # noqa: E402

FILE = "https://minobrnauki.gov.ru/upload/2025/04/svod.zip"
STUB = "<html><body><h1>Ведутся технические работы</h1></body></html>".encode("utf-8")


def redirected(to: str) -> httpx.Response:
    first = httpx.Response(302, headers={"Location": to}, request=httpx.Request("GET", FILE))
    response = httpx.Response(200, content=STUB, headers={"Content-Type": "text/html"}, request=httpx.Request("GET", to))
    response.history = [first]
    return response


def test_noaccess_redirect_is_blocked():
    response = redirected("https://noaccess.minobrnauki.gov.ru/maintenance_minobrnauki/")
    assert not_a_file(response, "svod.zip")
    assert problem_kind(response) == "blocked"


def test_other_html_page_is_maintenance():
    assert problem_kind(redirected("https://minobrnauki.gov.ru/maintenance/")) == "maintenance"
    plain = httpx.Response(200, content=STUB, request=httpx.Request("GET", FILE))
    assert problem_kind(plain) == "maintenance"


def test_blocked_is_not_retried():
    run = {"status": "failed", "trigger_type": "schedule", "error_kind": "blocked",
           "finished_at": datetime(2026, 12, 9, tzinfo=timezone.utc)}
    assert KINDS["blocked"]["retry"] is False
    plan = retry_plan([run], after_hours=6, max_retries=3)
    assert plan == {"mode": "no_retry"}
    message = engineer_message("Своды формы № 1-ПК", "blocked", plan)
    assert "данные не доступны" in message and "скачать вручную" in message.lower()


def test_old_runs_recognised_by_text():
    assert kind_of({"status": "failed", "error_message": "переадресация на https://noaccess.minobrnauki.gov.ru/x"}) == "blocked"
    assert kind_of({"status": "failed", "error_message": "2025 – Данные не доступны. Попробуйте скачать вручную"}) == "blocked"


def test_upload_year_from_run():
    assert upload_year("minobr_1pk", "blocked", {"failed_year": 2025}) == 2025
    assert upload_year("minobr_1pk", "blocked", {"years": [2024]}) == 2024
    assert upload_year("minobr_1pk", "maintenance", {"failed_year": 2025}) is None
    assert upload_year("rosstat_labour", "blocked", {"failed_year": 2025}) is None


def test_expected_types_by_year():
    assert expected_types(2025) == (".zip",)
    assert expected_types(2018) == (".rar",)
    assert expected_types(2016) == (".xlsx", ".xls")


def test_check_year():
    books = {"РФ.xlsx": SimpleNamespace(year=2024), "Москва.xlsx": SimpleNamespace(year=2024), "без года": SimpleNamespace(year=None)}
    check_year(2024, books)
    check_year(2024, {"a": SimpleNamespace(year=None)})
    with pytest.raises(RunParamsError, match="свод за 2024 год"):
        check_year(2025, books)


def test_upload_params(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "runtime_root", lambda: tmp_path)
    folder = tmp_path / "files" / "minobr_1pk" / "upload"
    folder.mkdir(parents=True)
    (folder / "2025_abc.zip").write_bytes(b"PK\x03\x04")
    source = Minobr1PkSource()
    source.validate_params({"years": [2025], "upload": "2025_abc.zip", "file_name": "Своды 1-ПК 2025.zip"})
    with pytest.raises(RunParamsError, match="один год"):
        source.validate_params({"years": [2024, 2025], "upload": "2025_abc.zip"})
    with pytest.raises(RunParamsError, match="не найден"):
        source.validate_params({"years": [2025], "upload": "нет.zip"})
    # Путь из параметров не выходит за папку загрузок
    assert upload_path("../../secrets.json").parent == folder.resolve()
