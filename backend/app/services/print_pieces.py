"""What an order took of its prints, written on them (spec drukarmy-shipping, §6) – the one writer.

An order receives its prints' parts, or gives them to free stock, and its books say so by the line and the part.
Of which print they were nobody could tell later, and the answer matters twice: when a piece of a print turns out
bad – was it on the print still, or used already? – and when the order or its line is deleted and takes its books
with it. So it is written on the print's own rows (``print_archive_parts``):

* ``taken`` (m338) – pieces the order the print is in received or gave away, written in the transaction that does it
  (:func:`write_taken`); the prints of an order together say what its books say. A print that leaves the order, or
  goes to a line it answers for otherwise, leaves its share to the prints that stay (:func:`pass_on`);
* ``used`` (m335) – the same, kept when the order or the line is gone (:func:`keep_used`).

Which print a piece was of nobody asks the person: a line's own prints come before the order's others, and the one
that ended first before the rest (``order_metrics.prints_giving``). What was received or given before m338 is not
written, and a defect of such a print counts as it did.

Flushes; the caller holds the order's row and commits.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.services.archive_write_scope import fresh_parts, lock_order_prints
from backend.app.services.order_metrics import (
    OrderContext,
    gone_by_line_part,
    load_order_context,
    prints_giving,
    used_of_prints,
)


def _rows(ctx: OrderContext) -> dict[int, PrintArchivePart]:
    return {row.id: row for rows in ctx.archive_parts_by_archive.values() for row in rows}


async def write_taken(db: AsyncSession, project_id: int, before: Mapping[tuple[int, int], int]) -> None:
    """The order has just received or given pieces: write on its prints what their share is. ``before`` – what its
    books said then (``order_metrics.gone_by_line_part``). The prints are held since before that was read
    (``archive_write_scope.lock_order_prints``), so no defect came between the reading and this."""
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return
    more = {key: gone - before.get(key, 0) for key, gone in gone_by_line_part(ctx).items()}
    _add(ctx, {key: pieces for key, pieces in more.items() if pieces > 0})
    await db.flush()


def _add(ctx: OrderContext, wanted: Mapping[tuple[int, int], int]) -> None:
    rows = _rows(ctx)
    for row_id, pieces in prints_giving(ctx, wanted).items():
        rows[row_id].taken += pieces


async def pass_on(
    db: AsyncSession, project_id: int, archive_ids: Collection[int], change: Callable[[OrderContext], OrderContext]
) -> None:
    """These prints are about to leave the order or to stand under another of its lines (``change``). What was
    taken of them, and they will not answer for, is the other prints' from now on, as long as they have any: the
    goods stay where they are, and the print that goes hands over what is good of it. Whether its bad pieces were
    written off there already nobody can tell: as many good ones of the others stay counted as taken.

    The caller holds the prints that go, so the others are not waited for (``product_gate.ProductBusy``)."""
    await lock_order_prints(db, project_id, wait=False)
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return
    then, moving = change(ctx), set(archive_ids)
    stands, gone = then.objects_of_rows(), gone_by_line_part(then)
    owed: dict[int | None, int] = {}
    for (_line_id, part_id), pieces in gone.items():
        owed[then.object_of(part_id)] = owed.get(then.object_of(part_id), 0) + pieces
    going = []
    for row in _rows(ctx).values():
        if row.archive_id in moving:
            going.append(row)
        elif stands.get(row.id) is not None:
            owed[stands[row.id]] = owed.get(stands[row.id], 0) - row.taken
    # By the object as it was: the print that goes may be all that made one of two parts.
    stood = ctx.objects_of_rows()
    freed: dict[int | None, int] = {}
    for row in going:
        here = stands.get(row.id)
        keeps = 0 if here is None else max(0, min(row.taken, owed.get(here, 0)))
        if here is not None:
            owed[here] = owed.get(here, 0) - keeps
        freed[stood.get(row.id)] = freed.get(stood.get(row.id), 0) + row.taken - keeps
        row.taken = keeps
    wanted = {}
    for (line_id, part_id), pieces in gone.items():
        here, was = then.object_of(part_id), ctx.object_of(part_id)
        wanted[(line_id, part_id)] = now = max(0, min(pieces, owed[here], freed.get(was, 0)))
        owed[here] -= now
        freed[was] = freed.get(was, 0) - now
    _add(then, wanted)
    await db.flush()


async def keep_used(db: AsyncSession, project_id: int, line_id: int | None = None) -> None:
    """Before an order, or one line of it, is deleted: what it received of its prints or gave to free
    stock is written on them. The books know it by the line, and go with it – the prints would look
    like ones nobody has counted.

    The prints are held before they are read: a 3MF that lands meanwhile makes their rows anew.
    Whoever holds one of them waits for nothing of ours – it is in an order whose row we hold."""
    prints = select(PrintArchive.id).where(PrintArchive.project_id == project_id).order_by(PrintArchive.id)
    await db.execute(prints.with_for_update())
    await fresh_parts(db, project_id)
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return
    rows = _rows(ctx)
    for row_id, (pieces, taken) in used_of_prints(ctx, line_id).items():
        rows[row_id].used += pieces
        rows[row_id].taken -= taken
    await db.flush()
