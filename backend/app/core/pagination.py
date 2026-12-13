"""Shared pagination / sorting helpers."""

from __future__ import annotations

from typing import Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

T = TypeVar("T")


class Page(BaseModel, Generic[T]):  # noqa: UP046 - explicit Generic keeps Pydantic schema names stable
    items: list[T]
    total: int
    page: int
    page_size: int


class PageParams:
    def __init__(
        self,
        page: int = Query(1, ge=1),
        page_size: int = Query(25, ge=1, le=200),
        sort: str | None = Query(None, description="field or -field for descending"),
    ):
        self.page = page
        self.page_size = page_size
        self.sort = sort


def paginate(
    db: Session, stmt: Select, params: PageParams, sortable: dict | None = None, scalars: bool = True
) -> tuple[list, int]:
    total = db.execute(select(func.count()).select_from(stmt.order_by(None).subquery())).scalar_one()
    if params.sort and sortable:
        key = params.sort.lstrip("-")
        column = sortable.get(key)
        if column is not None:
            stmt = stmt.order_by(None).order_by(column.desc() if params.sort.startswith("-") else column.asc())
    stmt = stmt.limit(params.page_size).offset((params.page - 1) * params.page_size)
    result = db.execute(stmt)
    rows = list(result.unique().scalars().all()) if scalars else list(result.all())
    return rows, total
