"""Веб-приложение, API и статический интерфейс."""
from __future__ import annotations

import logging
import re

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from dpo_monitor import __version__, paths
from dpo_monitor import backup as backup_job
from dpo_monitor.api import admin, auth, backup, dashboards, data, etl, forecast, guest, marker_review, pk, quality
from dpo_monitor.api.deps import csrf_protect
from dpo_monitor.api.translate import english_module
from dpo_monitor.db.pool import PoolClosed

log = logging.getLogger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(title="DPO Analytics", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(csrf_protect)])
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(backup.router)
    app.include_router(etl.router)
    app.include_router(data.router)
    app.include_router(quality.router)
    app.include_router(marker_review.router)
    app.include_router(forecast.router)
    app.include_router(dashboards.router)
    app.include_router(pk.router)
    app.include_router(guest.router)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("Необработанная ошибка в запросе %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Внутренняя ошибка сервера. Подробности в журнале."}, status_code=500)

    @app.exception_handler(PoolClosed)
    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(psycopg.InterfaceError)
    async def no_database(request: Request, exc: Exception) -> JSONResponse:
        if not backup_job.restoring():
            return await unhandled(request, exc)
        return JSONResponse({"detail": "Идёт восстановление из копии. Система вернётся через несколько минут."},
                            status_code=503, headers={"Retry-After": "10"})

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
        )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path == "/" or request.url.path.startswith("/static/"):
            # После обновления пакета браузер не должен брать старые модули из кеша
            response.headers["Cache-Control"] = "no-cache"
        return response

    frontend = paths.frontend_dir()

    @app.get("/static/en/{name}", include_in_schema=False)
    def english(name: str) -> Response:
        source = english_module(frontend, name) if re.fullmatch(r"[\w-]+\.js", name) else None
        if source is None:
            raise HTTPException(404, "Файл не найден")
        return Response(source, media_type="text/javascript; charset=utf-8")

    app.mount("/static", StaticFiles(directory=frontend), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(frontend / "index.html")

    return app
