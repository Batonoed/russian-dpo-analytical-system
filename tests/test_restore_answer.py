"""Пока база восстанавливается из копии, запросы получают код 503 и понятное сообщение, в остальное время сбой остаётся сбоем."""
import sys
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dpo_monitor import backup  # noqa: E402
from dpo_monitor.api.app import create_app  # noqa: E402
from dpo_monitor.db import pool  # noqa: E402

TEXT = "Идёт восстановление из копии. Система вернётся через несколько минут."


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(pool, "_pool", None)  # на время восстановления пул закрыт
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/api/setup/status", "/api/guest/status"])
def test_restore_is_explained(client, monkeypatch, path):
    monkeypatch.setattr(backup, "_job", {"kind": "restore", "status": "running"})
    answer = client.get(path)
    assert answer.status_code == 503 and answer.json() == {"detail": TEXT} and answer.headers["retry-after"] == "10"
    assert client.get("/api/health").status_code == 200


@pytest.mark.parametrize("job", [None, {"kind": "backup", "status": "running"}, {"kind": "restore", "status": "success"}])
def test_other_failures_stay_errors(client, monkeypatch, job):
    monkeypatch.setattr(backup, "_job", job)
    answer = client.get("/api/setup/status")
    assert answer.status_code == 500 and "Внутренняя ошибка" in answer.json()["detail"]


def test_broken_connection_during_restore(client, monkeypatch):
    """Соединения, открытые до восстановления, обрывает сам сервер базы."""
    monkeypatch.setattr(backup, "_job", {"kind": "restore", "status": "running"})
    for error in (psycopg.errors.AdminShutdown("соединение закрыто"), psycopg.InterfaceError("the connection is closed")):
        def broken(role, error=error):
            raise error

        monkeypatch.setattr("dpo_monitor.api.auth.connection", broken)
        assert client.get("/api/setup/status").status_code == 503
