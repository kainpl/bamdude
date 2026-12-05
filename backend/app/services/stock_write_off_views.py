"""Write-off acts as the lists and the document read them. Read-only — ``services/stock_write_offs.py``
writes. Everything comes from the act's snapshot: the lines, the units, the organisation, the basis
and the performer."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.schemas.listing import DispatchNoteLine, DispatchNoteSupplier, StockIssueSummaryLine
from backend.app.schemas.project import LineConfigurationSummaryOut
from backend.app.schemas.stock_batches import WriteOffOut, WriteOffRow
from backend.app.services.entity_codes import code_for
from backend.app.services.stock_issue_views import SUMMARY_LINES


async def act_rows(db: AsyncSession, acts: Sequence[StockWriteOff]) -> list[WriteOffRow]:
    """The rows for ``acts``, in the order given — two statements for a page of any size."""
    ids = [act.id for act in acts]
    if not ids:
        return []
    counts = dict(
        (
            await db.execute(
                select(StockWriteOffLine.write_off_id, func.count(StockWriteOffLine.id))
                .where(StockWriteOffLine.write_off_id.in_(ids))
                .group_by(StockWriteOffLine.write_off_id)
            )
        ).all()
    )
    summary: dict[int, list[StockIssueSummaryLine]] = {act_id: [] for act_id in ids}
    for line in (
        await db.execute(
            select(StockWriteOffLine)
            .where(StockWriteOffLine.write_off_id.in_(ids), StockWriteOffLine.position <= SUMMARY_LINES)
            .order_by(StockWriteOffLine.write_off_id, StockWriteOffLine.position)
        )
    ).scalars():
        summary[line.write_off_id].append(
            StockIssueSummaryLine(
                product_name=line.product_name,
                part_name=line.part_name,
                quantity=line.quantity,
                configuration=None if line.part_name else LineConfigurationSummaryOut(**(line.configuration or {})),
            )
        )
    return [
        WriteOffRow(
            id=act.id,
            code=code_for("write_off", act.id),
            created_at=act.created_at,
            note=act.note,
            units=act.units,
            lines_count=counts.get(act.id, 0),
            summary=summary[act.id],
            created_by_name=act.created_by_name,
            project_id=act.project_id,
            order_code=act.order_code,
            order_name=act.order_name,
            order_external_id=act.order_external_id,
        )
        for act in acts
    ]


async def act_out(db: AsyncSession, act: StockWriteOff) -> WriteOffOut:
    """The whole act."""
    lines = (
        (
            await db.execute(
                select(StockWriteOffLine)
                .where(StockWriteOffLine.write_off_id == act.id)
                .order_by(StockWriteOffLine.position)
            )
        )
        .scalars()
        .all()
    )
    [row] = await act_rows(db, [act])
    return WriteOffOut(
        **row.model_dump(),
        supplier=DispatchNoteSupplier(**(act.supplier or {})),
        lines=[
            DispatchNoteLine(
                position=line.position,
                product_id=line.product_id,
                product_name=line.product_name,
                sku=line.sku,
                configuration=LineConfigurationSummaryOut(**(line.configuration or {})),
                part_name=line.part_name,
                quantity=line.quantity,
            )
            for line in lines
        ],
    )
