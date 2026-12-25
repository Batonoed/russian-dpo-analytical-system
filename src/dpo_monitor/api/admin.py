"""Администрирование. Учётные записи, аудит, настройки."""
from __future__ import annotations

from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from dpo_monitor.api.auth import _validate_new_credentials
from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.db.pool import connection
from dpo_monitor.security import LOGIN_RE, hash_password, password_problems, verify_password
from dpo_monitor.settings import get_settings

router = APIRouter(prefix="/api/admin", tags=["admin"])
admin_only = require_role("admin")

AssignableRole = Literal["engineer", "methodist", "analyst"]


class UserCreate(BaseModel):
    login: str
    password: str
    role: AssignableRole


class UserUpdate(BaseModel):
    login: str | None = None
    password: str | None = None
    role: AssignableRole | None = None
    is_active: bool | None = None


class AccountUpdate(BaseModel):
    current_password: str
    login: str | None = None
    new_password: str | None = None


class SettingsUpdate(BaseModel):
    access_mode: Literal["local", "lan"] | None = None
    guest_enabled: bool | None = None


def _db_error(exc: psycopg.Error) -> HTTPException:
    if isinstance(exc, psycopg.errors.UniqueViolation):
        return HTTPException(status.HTTP_409_CONFLICT, "Пользователь с таким логином уже существует")
    if isinstance(exc, psycopg.errors.RaiseException):
        return HTTPException(status.HTTP_409_CONFLICT, exc.diag.message_primary or "Операция запрещена")
    if isinstance(exc, psycopg.errors.CheckViolation):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Недопустимое значение")
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Ошибка базы данных")


@router.get("/users")
def list_users(user: CurrentUser = Depends(admin_only)) -> list[dict]:
    with connection("admin") as conn:
        return conn.execute(
            """select u.id, u.login, u.role_code as role, r.name as role_name, u.is_active,
                      u.locked_until, u.created_at, u.last_login_at
                 from app.users u join app.roles r on r.code = u.role_code
                order by (u.role_code = 'admin') desc, u.login"""
        ).fetchall()


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    _validate_new_credentials(body.login, body.password)
    try:
        with connection("admin") as conn:
            new_id = conn.execute(
                "insert into app.users (login, password_hash, role_code) values (%s, %s, %s) returning id",
                (body.login, hash_password(body.password), body.role),
            ).fetchone()["id"]
            audit(conn, request, user, "user.created", "user", new_id, {"login": body.login, "role": body.role})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    return {"id": new_id}


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    if user_id == user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "Свою учётную запись изменяйте на вкладке «Моя учётная запись»")
    changes: dict[str, object] = {}
    try:
        with connection("admin") as conn:
            target = conn.execute("select login from app.users where id = %s for update", (user_id,)).fetchone()
            if not target:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Пользователь не найден")
            login = body.login if body.login is not None else target["login"]
            if body.login is not None:
                if not LOGIN_RE.match(body.login):
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Недопустимый логин")
                changes["login"] = body.login
            if body.password is not None:
                problems = password_problems(body.password, login, get_settings().security.min_password_length)
                if problems:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, ". ".join(problems))
                changes["password_hash"] = hash_password(body.password)
            if body.role is not None:
                changes["role_code"] = body.role
            if body.is_active is not None:
                changes["is_active"] = body.is_active
                if body.is_active:
                    changes["failed_logins"] = 0
                    changes["locked_until"] = None
            if not changes:
                return {"ok": True}
            assignments = ", ".join(f"{column} = %s" for column in changes)
            conn.execute(f"update app.users set {assignments} where id = %s", (*changes.values(), user_id))
            logged = {k: v for k, v in changes.items() if k != "password_hash"}
            if "password_hash" in changes:
                logged["password"] = "изменён"
            audit(conn, request, user, "user.updated", "user", user_id, logged)
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    return {"ok": True}


@router.delete("/users/{user_id}")
def delete_user(user_id: int, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    try:
        with connection("admin") as conn:
            row = conn.execute("delete from app.users where id = %s returning login, role_code", (user_id,)).fetchone()
            if not row:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Пользователь не найден")
            audit(conn, request, user, "user.deleted", "user", user_id, {"login": row["login"], "role": row["role_code"]})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    return {"ok": True}


@router.patch("/account")
def update_account(body: AccountUpdate, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    try:
        with connection("admin") as conn:
            row = conn.execute("select login, password_hash from app.users where id = %s for update", (user.id,)).fetchone()
            if not verify_password(row["password_hash"], body.current_password):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Текущий пароль указан неверно")
            login = body.login or row["login"]
            changes: dict[str, object] = {}
            if body.login and body.login != row["login"]:
                if not LOGIN_RE.match(body.login):
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Недопустимый логин")
                changes["login"] = body.login
            if body.new_password:
                problems = password_problems(body.new_password, login, get_settings().security.min_password_length)
                if problems:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, ". ".join(problems))
                changes["password_hash"] = hash_password(body.new_password)
            if not changes:
                return {"ok": True, "relogin": False}
            assignments = ", ".join(f"{column} = %s" for column in changes)
            conn.execute(f"update app.users set {assignments} where id = %s", (*changes.values(), user.id))
            audit(conn, request, user, "account.updated", "user", user.id,
                  {"login_changed": "login" in changes, "password_changed": "password_hash" in changes})
    except psycopg.Error as exc:
        raise _db_error(exc) from exc
    # Смена пароля завершает все сессии (триггер в БД)
    return {"ok": True, "relogin": "password_hash" in changes}


@router.get("/audit")
def audit_log(limit: int = Query(200, ge=1, le=1000), before: int | None = None,
              login: str | None = Query(None, max_length=64), group: str | None = Query(None, max_length=200),
              user: CurrentUser = Depends(admin_only)) -> dict:
    """Журнал аудита от новых записей к старым. before – номер последней показанной записи,
    group – начала названий действий через запятую («auth.,user.»)."""
    where, args = [], []
    if before:
        where.append("id < %s")
        args.append(before)
    if login:
        where.append("user_login = %s")
        args.append(login)
    if group:
        where.append("action like any (%s)")
        args.append([prefix.replace("%", "").replace("_", "\\_") + "%" for prefix in group.split(",") if prefix])
    clause = ("where " + " and ".join(where)) if where else ""
    with connection("admin") as conn:
        rows = conn.execute(
            f"""select id, occurred_at, user_login, action, object_type, object_id, details, client_ip
                  from app.audit_log {clause} order by id desc limit %s""", (*args, limit + 1)).fetchall()
        logins = [r["user_login"] for r in conn.execute(
            "select distinct user_login from app.audit_log where user_login is not null order by 1")]
    return {"rows": rows[:limit], "has_more": len(rows) > limit, "logins": logins}


@router.get("/settings")
def get_system_settings(user: CurrentUser = Depends(admin_only)) -> dict:
    with connection("admin") as conn:
        values = {r["key"]: r["value"] for r in conn.execute("select key, value from app.settings").fetchall()}
    return {"access_mode": values["server.access_mode"], "guest_enabled": values.get("guest.enabled") is True, "restart_required_note": "Изменение режима доступа вступает в силу после перезапуска"}


@router.put("/settings")
def put_system_settings(body: SettingsUpdate, request: Request, user: CurrentUser = Depends(admin_only)) -> dict:
    """Режим доступа действует после перезапуска, гостевой просмотр – сразу. В журнал попадают только изменения."""
    wanted = {"server.access_mode": body.access_mode, "guest.enabled": body.guest_enabled}
    changed = []
    with connection("admin") as conn:
        current = {r["key"]: r["value"] for r in conn.execute("select key, value from app.settings for update").fetchall()}
        for key, value in wanted.items():
            if value is None or current.get(key) == value:
                continue
            conn.execute("update app.settings set value = %s, updated_at = now(), updated_by = %s where key = %s",
                         (Jsonb(value), user.id, key))
            audit(conn, request, user, "settings.updated", "setting", key, {"value": value})
            changed.append(key)
    return {"ok": True, "restart_required": "server.access_mode" in changed}
