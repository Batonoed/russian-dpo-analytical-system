"""Общие зависимости API, текущий пользователь, проверка роли, аудит."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, status
from psycopg.types.json import Jsonb

from dpo_monitor.db.pool import connection
from dpo_monitor.security import token_hash
from dpo_monitor.settings import get_settings

SESSION_COOKIE = "dpo_session"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "dpo-monitor"


@dataclass
class CurrentUser:
    id: int
    login: str
    role: str
    session_hash: str


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def audit(conn, request: Request, user: CurrentUser | None, action: str, object_type: str | None = None,
          object_id: str | int | None = None, details: dict | None = None, login: str | None = None) -> None:
    conn.execute(
        """insert into app.audit_log (user_id, user_login, action, object_type, object_id, details, client_ip)
           values (%s, %s, %s, %s, %s, %s, %s)""",
        (user.id if user else None, user.login if user else login, action, object_type,
         None if object_id is None else str(object_id), Jsonb(details or {}), client_ip(request)),
    )


def csrf_protect(request: Request) -> None:
    """Изменяющие запросы принимаются только от своего интерфейса (заголовок и SameSite cookie)."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Запрос отклонён")


def current_user(request: Request) -> CurrentUser:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Требуется вход в систему")
    hashed = token_hash(token)
    hours = get_settings().security.session_hours
    with connection("auth") as conn:
        row = conn.execute(
            """select u.id, u.login, u.role_code, u.is_active, s.expires_at
                 from app.sessions s join app.users u on u.id = s.user_id
                where s.token_hash = %s""",
            (hashed,),
        ).fetchone()
        now = datetime.now(timezone.utc)
        if not row or row["expires_at"] <= now or not row["is_active"]:
            if row:
                conn.execute("delete from app.sessions where token_hash = %s", (hashed,))
                conn.commit()  # иначе ответ с ошибкой откатил бы удаление
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Сессия истекла, войдите снова")
        conn.execute("update app.sessions set last_seen_at = now(), expires_at = %s where token_hash = %s",
                     (now + timedelta(hours=hours), hashed))
    return CurrentUser(id=row["id"], login=row["login"], role=row["role_code"], session_hash=hashed)


def require_role(*roles: str):
    def checker(user: CurrentUser = Depends(current_user)) -> CurrentUser:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Недостаточно прав")
        return user

    return checker
