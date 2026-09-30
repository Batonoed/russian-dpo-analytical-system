"""API резервного копирования (администратор). Операции идут в фоновом потоке, интерфейс опрашивает состояние."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from dpo_monitor import backup
from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.db.pool import connection

router = APIRouter(prefix="/api/admin/backups", tags=["admin"])
admin_only = require_role("admin")


class NewBackup(BaseModel):
    note: str | None = Field(default=None, max_length=200)


def _error(exc: backup.BackupError) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.get("")
def list_backups(user: CurrentUser = Depends(admin_only)) -> dict:
    return {"items": backup.list_backups(), "job": backup.job(), "directory": str(backup.backups_dir()),
            "database_size": backup.database_size()}


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def create_backup(body: NewBackup, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    try:
        backup.start_backup(body.note, user.login)
    except backup.BackupError as exc:
        raise _error(exc) from exc
    with connection("auth") as conn:
        audit(conn, request, user, "backup.started", "backup", None, {"note": body.note})
    return {"job": backup.job()}


@router.post("/{name}/restore", status_code=status.HTTP_202_ACCEPTED)
def restore_backup(name: str, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    """Заменяет базу данными из копии, предварительно сохранив текущее состояние."""
    with connection("auth") as conn:
        audit(conn, request, user, "backup.restore_started", "backup", name, {})
    try:
        backup.start_restore(name, user.login)
    except backup.BackupError as exc:
        raise _error(exc) from exc
    return {"job": backup.job()}


@router.get("/{name}")
def download_backup(name: str, user: CurrentUser = Depends(admin_only)) -> FileResponse:
    try:
        path = backup.resolve(name)
    except backup.BackupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return FileResponse(path, media_type="application/octet-stream", filename=name)


@router.delete("/{name}")
def delete_backup(name: str, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    try:
        backup.delete(name)
    except backup.BackupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    with connection("auth") as conn:
        audit(conn, request, user, "backup.deleted", "backup", name, {})
    return {"ok": True}
