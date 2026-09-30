"""Жизненный цикл конвейера внутри приложения."""
from __future__ import annotations

from dpo_monitor.etl.runner import Runner
from dpo_monitor.etl.scheduler import Scheduler
from dpo_monitor.etl.sources import all_sources

runner: Runner | None = None
scheduler: Scheduler | None = None


def start(applied_scripts: list[str] | None = None) -> None:
    global runner, scheduler
    runner = Runner(all_sources())
    runner.sync_sources()
    runner.recover_interrupted()
    scheduler = Scheduler(runner)
    scheduler.start()
    # При запуске – новые файлы сборщика и пропущенные загрузки, затем пересчёт после обновления программы
    scheduler.check_on_startup()
    runner.after_upgrade(applied_scripts or [])


def stop(marts_grace_sec: float = 30) -> None:
    if scheduler:
        scheduler.shutdown()
    if runner:
        runner.shutdown(marts_grace_sec)
