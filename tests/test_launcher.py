"""Блокировка второго экземпляра."""
import json
import os
import subprocess
import sys
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor import paths  # noqa: E402
from dpo_monitor.launcher import InstanceLock  # noqa: E402


def make_lock(monkeypatch, tmp_path, data=None):
    monkeypatch.setattr(paths, "runtime_root", lambda: tmp_path)
    lock = InstanceLock()
    if data is not None:
        lock.path.write_text(json.dumps(data), encoding="utf-8")
    return lock


def test_running_instance_is_recognised(monkeypatch, tmp_path):
    lock = make_lock(monkeypatch, tmp_path)
    lock.acquire("http://127.0.0.1:8000/")
    assert lock.running_url() == "http://127.0.0.1:8000/"
    lock.release()
    assert lock.running_url() is None


def test_pid_reused_by_other_process_is_stale(monkeypatch, tmp_path):
    """PID из блокировки занят другим процессом, запущенным позже, – экземпляр не считается работающим."""
    started = psutil.Process().create_time()
    lock = make_lock(monkeypatch, tmp_path, {"pid": os.getpid(), "started": started - 3600, "url": "http://x/"})
    assert lock.running_url() is None


def test_old_lock_without_start_time(monkeypatch, tmp_path):
    other = subprocess.Popen(["cmd", "/c", "ping -n 30 127.0.0.1 > nul"] if os.name == "nt" else ["sleep", "30"])
    try:
        lock = make_lock(monkeypatch, tmp_path, {"pid": other.pid, "url": "http://x/"})
        assert lock.running_url() is None
        lock = make_lock(monkeypatch, tmp_path, {"pid": os.getpid(), "url": "http://x/"})
        assert lock.running_url() == "http://x/"
    finally:
        other.kill()


def test_dead_pid_and_broken_lock(monkeypatch, tmp_path):
    assert make_lock(monkeypatch, tmp_path, {"pid": 2 ** 31 - 1, "url": "http://x/"}).running_url() is None
    lock = make_lock(monkeypatch, tmp_path)
    lock.path.write_text("{", encoding="utf-8")
    assert lock.running_url() is None
