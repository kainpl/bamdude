"""Write-off acts — write off many rows at once, list the acts, open one (spec
workshop-write-offs-and-manual-issue, items 15–17)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._workshop_rights import bind_workshop_credentials, read_required, workshop_view
from backend.app.core.auth import RequireAnyPermission, RequirePermission, acting_user
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.models.user import User
from backend.app.schemas.stock_batches import WriteOffCreatedOut, WriteOffIn, WriteOffOut, WriteOffPage
from backend.app.services.entity_codes import code_for, id_from_query
from backend.app.services.list_paging import SortSpec, like_contains, page_meta, resolve_sort
from backend.app.services.stock_batches import BatchLine, StockBatchError, write_off_batch
from backend.app.services.stock_write_off_views import act_out, act_rows

router = APIRouter(prefix="/stock/write-offs", tags=["stock"], dependencies=[Depends(bind_workshop_credentials)])

_ACT_SORT = SortSpec(
    sql={
        "created": (StockWriteOff.created_at, False),
        "code": (StockWriteOff.id, False),
        "units": (StockWriteOff.units, False),
    },
    default="created-desc",
)


def batch_refusal(e: StockBatchError) -> HTTPException:
    """A changed shelf travels as a code with its rows, so the dialog re-reads them; every
    other refusal is its sentence (translated at the boundary)."""
    if e.rows is not None:
        return HTTPException(status_code=e.status, detail={"error": "stock_changed", "message": str(e), "rows": e.rows})
    return HTTPException(status_code=e.status, detail=str(e))


def _search(q: str):
    needle = like_contains(q)
    matches = [
        StockWriteOff.note.ilike(needle, escape="\\"),
        StockWriteOff.order_code.ilike(needle, escape="\\"),
        StockWriteOff.order_name.ilike(needle, escape="\\"),
        StockWriteOff.order_external_id.ilike(needle, escape="\\"),
        exists(
            select(StockWriteOffLine.id).where(
                StockWriteOffLine.write_off_id == StockWriteOff.id,
                or_(
                    StockWriteOffLine.product_name.ilike(needle, escape="\\"),
                    StockWriteOffLine.sku.ilike(needle, escape="\\"),
                    StockWriteOffLine.part_name.ilike(needle, escape="\\"),
                ),
            )
        ),
    ]
    act_id = id_from_query("write_off", q)
    if act_id is not None:
        matches.append(StockWriteOff.id == act_id)
    order_id = id_from_query("order", q, require_prefix=True)
    if order_id is not None:
        matches.append(StockWriteOff.project_id == order_id)
    return or_(*matches)


@router.post("", response_model=WriteOffCreatedOut, status_code=201)
async def write_off_stock(
    data: WriteOffIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.STOCK_ADJUST),
):
    """Write the rows off for good under one act — all of them or none (items 12–13, 15)."""
    actor = await acting_user(request, db, current_user)
    lines = [BatchLine(line.item_id, line.part_id, line.qty, line.expected, line.from_reserve) for line in data.lines]
    try:
        act = await write_off_batch(db, lines, note=data.note, actor=actor)
    except StockBatchError as e:
        raise batch_refusal(e) from e
    return WriteOffCreatedOut(id=act.id, code=code_for("write_off", act.id), units=act.units)


@router.get("", response_model=WriteOffPage)
async def list_write_offs(
    q: str | None = Query(None, description="WO code, OR code, reason, order, product, SKU, part"),
    project_id: int | None = Query(None),
    sort_by: str | None = Query(None, description="'<created|code|units>-<asc|desc>'; unknown → created-desc"),
    page: int = Query(1, ge=1),
    per_page: int = Query(24, ge=1, le=200),
    all: bool = Query(False, description="Skip pagination and return every matching act"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.STOCK_READ, Permission.ORDERS_READ),
):
    """The acts — the stock page's tab, and an order's acts for its readers (item 16)."""
    view = await workshop_view()
    if not (view.stock or (project_id is not None and view.orders)):
        raise read_required("stock")
    query = select(StockWriteOff)
    if project_id is not None:
        query = query.where(StockWriteOff.project_id == project_id)
    if q and q.strip():
        query = query.where(_search(q.strip()))
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    key, direction, _computed = resolve_sort(_ACT_SORT, sort_by)
    column, _nulls_last = _ACT_SORT.sql[key]
    if direction == "desc":
        query = query.order_by(column.desc(), StockWriteOff.id.desc())
    else:
        query = query.order_by(column.asc(), StockWriteOff.id.asc())
    if not all:
        query = query.limit(per_page).offset((page - 1) * per_page)
    acts = (await db.execute(query)).scalars().all()
    return WriteOffPage(items=await act_rows(db, acts), meta=page_meta(total, page, per_page, all))


@router.get("/{act_id}", response_model=WriteOffOut)
async def get_write_off(
    act_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.STOCK_READ, Permission.ORDERS_READ),
):
    """The act, drawn only from its snapshot (item 17); an order's act opens for its readers too."""
    act = await db.get(StockWriteOff, act_id)
    view = await workshop_view()
    if act is None:
        # A missing act answers a caller outside the stock as an act out of its reach does.
        if not view.stock:
            raise read_required("stock")
        raise HTTPException(status_code=404, detail="Write-off not found")
    if not (view.stock or (act.project_id is not None and view.orders)):
        raise read_required("stock")
    return await act_out(db, act)
