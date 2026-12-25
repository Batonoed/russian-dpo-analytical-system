"""API проверки словаря признаков разметкой (методист). Методика в etl/marker_review.py."""
from __future__ import annotations

import random
from datetime import date
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from dpo_monitor.api.deps import CurrentUser, audit, require_role
from dpo_monitor.db.pool import connection
from dpo_monitor.etl import marker_review
from dpo_monitor.etl.vacancy_rules import RULES_VERSION

router = APIRouter(prefix="/api/quality/marker-reviews", tags=["quality"])
methodist = require_role("methodist")
readers = require_role("methodist", "engineer")


class NewReview(BaseModel):
    size: int = Field(default=240, ge=40, le=600)
    name: str | None = Field(default=None, max_length=200)


class Label(BaseModel):
    label: Literal["dpo", "training", "none", "unclear"]
    comment: str | None = Field(default=None, max_length=1000)


class Note(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


def _items(conn, review_id: int) -> list[dict]:
    return conn.execute(
        """select id, position, vacancy_id, stratum, dpo_markers, training_markers, label, comment, labelled_at
             from meta.marker_review_items where review_id = %s order by position""", (review_id,)).fetchall()


def _review(conn, review_id: int) -> dict:
    review = conn.execute(
        """select r.*, u.login as created_login from meta.marker_reviews r
             left join app.users u on u.id = r.created_by where r.id = %s""", (review_id,)).fetchone()
    if not review:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Раунд не найден")
    return review


@router.get("")
def list_reviews(user: CurrentUser = Depends(readers)) -> list[dict]:
    with connection(user.role) as conn:
        return conn.execute(
            """select r.id, r.name, r.rules_version, r.status, r.created_at, r.finished_at, r.note, r.metrics,
                      u.login as created_login,
                      (select count(*) from meta.marker_review_items i where i.review_id = r.id) as total,
                      (select count(*) from meta.marker_review_items i where i.review_id = r.id and i.label is not null) as labelled
                 from meta.marker_reviews r left join app.users u on u.id = r.created_by
                order by r.id desc""").fetchall()


@router.post("")
def create_review(body: NewReview, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    """Новый раунд. Вакансии прошлых раундов не берутся, словарь мог настраиваться по ним."""
    seed = random.SystemRandom().randrange(10 ** 8)
    name = body.name or f"Проверка от {date.today().strftime('%d.%m.%Y')}"
    try:
        with connection("methodist") as conn:
            used = [r["vacancy_id"] for r in conn.execute("select distinct vacancy_id from meta.marker_review_items").fetchall()]
            rows, strata = marker_review.build_sample(conn, body.size, seed, used)
            if len(rows) < 20:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                    "Для проверки не хватает вакансий. Загрузите вакансии «Работы России» "
                                    "или дождитесь накопления новых")
            review_id = conn.execute(
                """insert into meta.marker_reviews (name, rules_version, seed, strata, created_by)
                   values (%s, %s, %s, %s, %s) returning id""",
                (name, RULES_VERSION, seed, Jsonb(strata), user.id)).fetchone()["id"]
            with conn.cursor().copy("""copy meta.marker_review_items (review_id, position, vacancy_id, stratum,
                                        dpo_markers, training_markers) from stdin""") as copy:
                for position, row in enumerate(rows, 1):
                    copy.write_row((review_id, position, row["vacancy_id"], row["stratum"],
                                    row["dpo_markers"] or [], row["training_markers"] or []))
            audit(conn, request, user, "marker_review.created", "marker_review", review_id,
                  {"size": len(rows), "strata": len(strata), "rules_version": RULES_VERSION})
    except psycopg.Error as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Выборка не построена") from exc
    return {"id": review_id, "total": len(rows), "strata": len(strata),
            "population": sum(s["population"] for s in strata.values())}


@router.get("/{review_id}")
def review_detail(review_id: int, intervals: bool = Query(True), user: CurrentUser = Depends(readers)) -> dict:
    with connection(user.role) as conn:
        review = _review(conn, review_id)
        items = _items(conn, review_id)
    review["summary"] = review["metrics"] or marker_review.summary(items, review["strata"], with_intervals=intervals)
    review["labels"] = marker_review.LABELS
    return review


@router.get("/{review_id}/next")
def next_item(review_id: int, item_id: int | None = None, user: CurrentUser = Depends(methodist)) -> dict:
    """Следующая вакансия. Решение словаря не показывается, разметка слепая."""
    with connection("methodist") as conn:
        review = _review(conn, review_id)
        where, args = ("i.id = %s", (review_id, item_id)) if item_id else ("i.label is null", (review_id,))
        item = conn.execute(
            f"""select i.id, i.position, i.vacancy_id, i.label, i.comment, v.job_name, v.specialisation, v.work_places,
                       v.salary_min, v.salary_max, v.vacancy_url, t.name as territory,
                       s.requirements, s.duty, s.qualification
                  from meta.marker_review_items i
                  join core.vacancies v on v.vacancy_id = i.vacancy_id
                  join stg.trudvsem_vacancies s on s.vacancy_id = v.vacancy_id and s.date_modify = v.date_modify
                  left join core.territories t on t.code = v.territory_code
                 where i.review_id = %s and {where} order by i.position limit 1""", args).fetchone()
        progress = conn.execute(
            """select count(*) as total, count(label) as labelled from meta.marker_review_items where review_id = %s""",
            (review_id,)).fetchone()
    if not item:
        return {"item": None, "progress": progress, "status": review["status"]}
    for field in ("requirements", "duty", "qualification"):
        item[field] = marker_review.mask_contacts(item[field])
    item["job_name"] = marker_review.mask_contacts(item["job_name"], 300)
    return {"item": item, "progress": progress, "status": review["status"]}


@router.post("/{review_id}/items/{item_id}")
def set_label(review_id: int, item_id: int, body: Label, user: CurrentUser = Depends(methodist)) -> dict:
    """Сохраняет метку и возвращает решение словаря."""
    with connection("methodist") as conn:
        if _review(conn, review_id)["status"] == "done":
            raise HTTPException(status.HTTP_409_CONFLICT, "Раунд завершён, его метки не меняются. Начните новый раунд")
        row = conn.execute(
            """update meta.marker_review_items set label = %s, comment = %s, labelled_by = %s, labelled_at = now()
                where id = %s and review_id = %s returning dpo_markers, training_markers""",
            (body.label, body.comment, user.id, item_id, review_id)).fetchone()
        if not row:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Строка выборки не найдена")
        progress = conn.execute(
            "select count(*) as total, count(label) as labelled from meta.marker_review_items where review_id = %s",
            (review_id,)).fetchone()
    decision = "dpo" if row["dpo_markers"] else "training" if row["training_markers"] else "none"
    return {"ok": True, "progress": progress, "decision": decision, "agreed": decision == body.label,
            "dpo_markers": row["dpo_markers"], "training_markers": row["training_markers"]}


@router.post("/{review_id}/finish")
def finish_review(review_id: int, body: Note, request: Request, user: CurrentUser = Depends(methodist)) -> dict:
    """Замораживает итог раунда."""
    with connection("methodist") as conn:
        review = _review(conn, review_id)
        if review["status"] == "done":
            raise HTTPException(status.HTTP_409_CONFLICT, "Раунд уже завершён")
        items = _items(conn, review_id)
        result = marker_review.summary(items, review["strata"])
        if not result["counted"]:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Нет ни одной метки, итог считать не по чему")
        conn.execute("""update meta.marker_reviews set status = 'done', finished_at = now(), metrics = %s, note = %s
                         where id = %s""", (Jsonb(result), body.note, review_id))
        audit(conn, request, user, "marker_review.finished", "marker_review", review_id,
              {"labelled": result["labelled"], "estimate": result["estimate"]})
    return {"ok": True, "summary": result}
