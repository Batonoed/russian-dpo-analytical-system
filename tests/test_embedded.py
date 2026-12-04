"""Подготовка бинарников встроенного PostgreSQL."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor import paths  # noqa: E402
from dpo_monitor.db import embedded  # noqa: E402
from dpo_monitor.db.embedded import EXE, EmbeddedPostgres  # noqa: E402


def make_install(root: Path, content: str) -> None:
    (root / "bin").mkdir(parents=True)
    (root / "bin" / f"postgres{EXE}").write_text(content, encoding="utf-8")
    (root / "bin" / f"pg_ctl{EXE}").write_text(content, encoding="utf-8")


def make_pg(monkeypatch, tmp_path, running: bool) -> EmbeddedPostgres:
    source = tmp_path / "source"
    make_install(source, "новая версия")
    monkeypatch.setattr(paths, "runtime_root", lambda: tmp_path / "home")
    monkeypatch.setattr(embedded, "_source_install_dir", lambda: source)
    pg = EmbeddedPostgres(55432)
    make_install(pg.install_dir, "прежняя версия")
    monkeypatch.setattr(pg, "is_running", lambda: running)
    return pg


def test_binaries_of_running_server_are_kept(monkeypatch, tmp_path):
    """Запущенный сервер держит файлы. Установка не трогается, а не удаляется наполовину."""
    pg = make_pg(monkeypatch, tmp_path, running=True)
    pg.prepare_binaries()
    assert (pg.install_dir / "bin" / f"postgres{EXE}").read_text(encoding="utf-8") == "прежняя версия"
    assert (pg.install_dir / "bin" / f"pg_ctl{EXE}").exists()


def test_binaries_are_replaced_when_server_stopped(monkeypatch, tmp_path):
    pg = make_pg(monkeypatch, tmp_path, running=False)
    pg.prepare_binaries()
    assert (pg.install_dir / "bin" / f"postgres{EXE}").read_text(encoding="utf-8") == "новая версия"
    assert (pg.install_dir / ".source").exists()
    assert not pg.install_dir.with_name(pg.install_dir.name + ".new").exists()
    # повторный вызов с той же поставкой ничего не копирует
    (pg.install_dir / "bin" / "marker").write_text("x", encoding="utf-8")
    pg.prepare_binaries()
    assert (pg.install_dir / "bin" / "marker").exists()


def test_is_running_without_binaries(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "runtime_root", lambda: tmp_path)
    assert EmbeddedPostgres(55432).is_running() is False
