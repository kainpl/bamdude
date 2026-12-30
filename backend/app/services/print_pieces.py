"""What an order took of its prints, written on them (spec drukarmy-shipping, §6) – the one writer.

An order receives its prints' parts, or gives them to free stock, and its books say so by the line and the part.
Of which print they were nobody could tell later, and the answer matters twice: when a piece of a print turns out
bad – was it on the print still, or used already? – and when the order or its line is deleted and takes its books
with it. So it is written on the print's own rows (``print_archive_parts``):

* ``taken`` (m338) – pieces the order the print is in received or gave away, written in the transaction that does it
  (:func:`write_taken`); the prints of an order together say what its books say. A print that leaves the order, or
  goes to a line it answers for otherwise, leaves its share to the prints that stay (:func:`pass_on`), and stays
  itself where they do not have as many good pieces;
* ``used`` (m335) – the same, kept when the order or the line is gone (:func:`keep_used`).

Which print a piece was of nobody asks the person: a line's own prints come before the order's others, one of another
product's plate after the rest, and the one that ended first before the others (``order_metrics.prints_giving``).
What was received or given before m338 is not written, and a defect of such a print counts as it did.

Flushes; the caller holds the order's row and commits.
"""

from __future__ import annotations

from collections import defaultdict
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
    shortage,
    taken_as,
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
) -> bool:
    """These prints are about to leave the order, or to stand under another of its lines or under none
    (``change``). What was taken of them, and they will not answer for, is the other prints' from now on: the
    goods stay where they are, and the print that goes hands over what is good of it. Whether its bad pieces were
    written off there already nobody can tell: as many good ones of the others stay counted as taken.

    False – the others do not have so many good ones: those pieces would be counted once more, and nothing is
    written.

    The caller holds the prints that go, so the others are not waited for (``product_gate.ProductBusy``)."""
    ctx = await load_order_context(db, project_id)
    if ctx is None or _after(ctx, change(ctx), archive_ids) == {}:
        return True
    await lock_order_prints(db, project_id, wait=False)
    ctx = await load_order_context(db, project_id)
    if (now := _after(ctx, change(ctx), archive_ids)) is None:
        return False
    rows = _rows(ctx)
    for row_id, taken in now.items():
        rows[row_id].taken = taken
    await db.flush()
    return True


def _after(ctx: OrderContext, then: OrderContext, archive_ids: Collection[int]) -> dict[int, int] | None:
    """``print_archive_parts.id → taken`` of the rows that say something else once the order is ``then``; None –
    it would be left with goods no print answers for. A print that stays where it is may answer for another
    object then: two products' parts are one by a print of both. One no product counts any more answers for the
    part it was taken as (``order_metrics.taken_as``)."""
    stands, stood = then.objects_of_rows(), ctx.objects_of_rows()
    gone = gone_by_line_part(then)
    for row_id, part_id in taken_as(ctx, gone).items():
        stood[row_id] = ctx.object_of(part_id)
        if row_id in stands and stands[row_id] is None:
            stands[row_id] = then.object_of(part_id)
    owed: dict[int | None, int] = defaultdict(int)
    for (_line_id, part_id), pieces in gone.items():
        owed[then.object_of(part_id)] += pieces
    rows, moving = _rows(ctx), set(archive_ids)
    taken: dict[int, int] = {}
    # By the object as it was: the print that goes may be all that made one of two parts.
    freed: dict[int | None, int] = defaultdict(int)
    for row in sorted(rows.values(), key=lambda row: row.archive_id in moving):
        here, was = stands.get(row.id), stood.get(row.id)
        if was is None:
            # Its product has no such part any more: there is nothing to answer for, and nobody to ask.
            taken[row.id] = row.taken if row.id in stands else 0
            continue
        taken[row.id] = keeps = 0 if here is None else max(0, min(row.taken, owed[here]))
        owed[here] -= keeps
        freed[was] += row.taken - keeps
    wanted, lost = {}, defaultdict(int)
    for (line_id, part_id), pieces in gone.items():
        here, was = then.object_of(part_id), ctx.object_of(part_id)
        wanted[(line_id, part_id)] = now = max(0, min(pieces, owed[here], freed[was]))
        owed[here] -= now
        freed[was] -= now
        lost[here] += now
    for row_id, pieces in prints_giving(then, wanted, taken).items():
        taken[row_id] += pieces
        lost[stands[row_id]] -= pieces
    if any(lost.values()):
        # What a person counted in beside the prints (``order_recount``) answers for them too.
        short = shortage(then)
        if any(pieces and short.get(key, (0, 0))[0] for key, pieces in lost.items()):
            return None
    return {row_id: pieces for row_id, pieces in taken.items() if pieces != rows[row_id].taken}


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
