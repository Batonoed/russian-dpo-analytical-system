"""Первичная настройка, вход и выход."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel

from dpo_monitor.api.deps import SESSION_COOKIE, CurrentUser, audit, client_ip, current_user
from dpo_monitor.api.tabs import tabs_for
from dpo_monitor.db.pool import connection
from dpo_monitor.etl.scheduler import system_timezone
from dpo_monitor.security import LOGIN_RE, hash_password, new_session_token, password_problems, verify_password
from dpo_monitor.settings import get_settings

router = APIRouter(prefix="/api", tags=["auth"])


class Credentials(BaseModel):
    login: str
    password: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


def _validate_new_credentials(login: str, password: str) -> None:
    problems = []
    if not LOGIN_RE.match(login):
        problems.append("Логин должен содержать 3–64 символа (латинские буквы, цифры, точка, дефис, подчёркивание)")
    problems += password_problems(password, login, get_settings().security.min_password_length)
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, ". ".join(problems))


def _start_session(conn, request: Request, response: Response, user_id: int) -> None:
    token, hashed = new_session_token()
    hours = get_settings().security.session_hours
    conn.execute(
        """insert into app.sessions (token_hash, user_id, expires_at, client_ip, user_agent)
           values (%s, %s, %s, %s, %s)""",
        (hashed, user_id, datetime.now(timezone.utc) + timedelta(hours=hours), client_ip(request),
         (request.headers.get("user-agent") or "")[:300]),
    )
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="strict", max_age=hours * 3600, path="/")


def _me(user_id: int, login: str, role: str) -> dict:
    with connection("auth") as conn:
        role_name = conn.execute("select name from app.roles where code = %s", (role,)).fetchone()["name"]
    # Расписания и системный журнал идут по часам компьютера, интерфейс переводит их в выбранное время
    offset = datetime.now(system_timezone()).utcoffset() or timedelta(0)
    return {"id": user_id, "login": login, "role": role, "role_name": role_name, "tabs": tabs_for(role),
            "utc_offset": round(offset.total_seconds() / 60)}


@router.get("/setup/status")
def setup_status() -> dict:
    with connection("auth") as conn:
        has_users = conn.execute("select exists (select 1 from app.users) as e").fetchone()["e"]
    return {"needs_setup": not has_users}


@router.post("/setup")
def setup(body: Credentials, request: Request, response: Response) -> dict:
    _validate_new_credentials(body.login, body.password)
    try:
        with connection("auth") as conn:
            user_id = conn.execute("select app.create_first_admin(%s, %s) as id",
                                   (body.login, hash_password(body.password))).fetchone()["id"]
            conn.execute("update app.users set last_login_at = now() where id = %s", (user_id,))
            audit(conn, request, None, "setup.admin_created", "user", user_id, login=body.login)
            _start_session(conn, request, response, user_id)
    except psycopg.errors.RaiseException as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Первичная настройка уже выполнена") from exc
    return _me(user_id, body.login, "admin")


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response) -> dict:
    sec = get_settings().security
    generic_error = HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный логин или пароль")
    with connection("auth") as conn:
        row = conn.execute(
            """select id, login, password_hash, role_code, is_active, failed_logins, locked_until
                 from app.users where lower(login) = lower(%s) for update""",
            (body.login,),
        ).fetchone()
        now = datetime.now(timezone.utc)
        if row and row["locked_until"] and row["locked_until"] > now:
            audit(conn, request, None, "auth.login_locked", "user", row["id"], login=body.login)
            # Запись аудита фиксируется до ответа с ошибкой
            conn.commit()
            minutes = max(1, -(-(row["locked_until"] - now).total_seconds() // 60))
            raise HTTPException(status.HTTP_423_LOCKED, "Учётная запись заблокирована после неудачных попыток входа. "
                                f"Повторите через {minutes:.0f} мин или обратитесь к администратору")
        if not verify_password(row["password_hash"] if row else None, body.password) or not row["is_active"]:
            if row:
                failed = row["failed_logins"] + 1
                locked_until = now + timedelta(minutes=sec.lockout_minutes) if failed >= sec.max_failed_logins else None
                conn.execute("update app.users set failed_logins = %s, locked_until = %s where id = %s",
                             (0 if locked_until else failed, locked_until, row["id"]))
            audit(conn, request, None, "auth.login_failed", "user", row["id"] if row else None, login=body.login)
            # Счётчик неудач фиксируется до ответа с ошибкой
            conn.commit()
            raise generic_error
        conn.execute("update app.users set failed_logins = 0, locked_until = null, last_login_at = now() where id = %s",
                     (row["id"],))
        user = CurrentUser(row["id"], row["login"], row["role_code"], "")
        conn.execute("delete from app.sessions where expires_at < now()")
        audit(conn, request, user, "auth.login")
        _start_session(conn, request, response, row["id"])
    return _me(row["id"], row["login"], row["role_code"])


@router.post("/auth/logout")
def logout(request: Request, response: Response, user: CurrentUser = Depends(current_user)) -> dict:
    with connection("auth") as conn:
        conn.execute("delete from app.sessions where token_hash = %s", (user.session_hash,))
        audit(conn, request, user, "auth.logout")
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.post("/auth/password")
def change_password(body: PasswordChange, request: Request, user: CurrentUser = Depends(current_user)) -> dict:
    """Смена своего пароля, доступна каждой роли. Все сеансы пользователя завершает триггер базы."""
    with connection("auth") as conn:
        row = conn.execute("select password_hash from app.users where id = %s for update", (user.id,)).fetchone()
        if not verify_password(row["password_hash"], body.current_password):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Текущий пароль указан неверно")
        problems = password_problems(body.new_password, user.login, get_settings().security.min_password_length)
        if body.new_password == body.current_password:
            problems.append("Новый пароль совпадает с текущим")
        if problems:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, ". ".join(problems))
        conn.execute("update app.users set password_hash = %s where id = %s", (hash_password(body.new_password), user.id))
        audit(conn, request, user, "account.updated", "user", user.id, {"login_changed": False, "password_changed": True})
    return {"ok": True}


@router.get("/auth/me")
def me(user: CurrentUser = Depends(current_user)) -> dict:
    return _me(user.id, user.login, user.role)
