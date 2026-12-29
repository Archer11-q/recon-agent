"""三账明细分页筛选与单订单四表联查路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from api.auth import AuthUser, get_current_user
from api.dataset_loader import DATASET_INJECTED, DatasetLoader, default_loader

router = APIRouter(tags=["ledgers"])


def _loader(request: Request) -> DatasetLoader:
    return getattr(request.app.state, "loader", default_loader)


@router.get("/api/ledgers/{table}")
def list_ledger_table(
    table: str,
    request: Request,
    dataset: str = Query(default=DATASET_INJECTED),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    order_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    min_cents: int | None = Query(default=None),
    max_cents: int | None = Query(default=None),
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    return _loader(request).query_ledger_page(
        dataset,
        table,
        page=page,
        page_size=page_size,
        order_id=order_id,
        status=status,
        date_from=date_from,
        date_to=date_to,
        min_cents=min_cents,
        max_cents=max_cents,
    )


@router.get("/api/orders/{order_id}/reconcile-view")
def order_reconcile_view(
    order_id: str,
    request: Request,
    dataset: str = Query(default=DATASET_INJECTED),
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    return _loader(request).get_reconcile_view(dataset, order_id)
