"""What an order took of its prints, written on them (spec drukarmy-shipping, §6) – the one writer.

An order receives its prints' parts, or gives them to free stock, and its books say so by the line and the part.
Of which print they were nobody could tell later, and the answer matters twice: when a piece of a print turns out
bad – was it on the print still, or used already? – and when the order or its line is deleted and takes its books
with it. So it is written on the print's own rows (``print_archive_parts``):

* ``taken`` (m338) – pieces the order the print is in received or gave away, written in the transaction that does it
  (:func:`write_taken`); the prints of an order together say what its books say. A print that leaves the order, or
  goes to a line it answers for otherwise, leaves its share to the prints that stay (:func:`pass_on`), and stays
  itself where they do not have as many good pieces;
* ``taken_for`` (m340) – the products of the order the print's plate belonged to then. A file may be taken out of
  its product later, or go to another, and without this nobody could tell whose the pieces were: every reading of
  the order asks it beside today's plates (``OrderContext.claiming``). It goes when the print leaves the order, and
  is told when a product goes (:func:`repoint_product`);
* ``used`` (m335) – ``taken``, kept when the order or the line is gone (:func:`keep_used`).

Which print a piece was of nobody asks the person: a line's own prints come before the order's others, one of another
product's plate after the rest, and the one that ended first before the others (``order_metrics.prints_giving``).
What was received or given before m338 is not written, and a defect of such a print counts as it did.

Flushes; the caller holds the order's row and commits.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping

from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.services.archive_write_scope import fresh_parts, lock_order_prints
from backend.app.services.order_metrics import (
    IN_CHUNK,
    OrderContext,
    gone_by_line_part,
    load_order_context,
    prints_giving,
    shortage,
    used_of_prints,
)
from backend.app.services.product_gate import lock_nowait


def _rows(ctx: OrderContext) -> dict[int, PrintArchivePart]:
    return {row.id: row for rows in ctx.archive_parts_by_archive.values() for row in rows}


async def write_taken(db: AsyncSession, project_id: int, before: Mapping[tuple[int, int], int]) -> None:
    """The order has just received or given pieces: write on its prints what their share is. ``before`` – what its
    books said then (``order_metrics.gone_by_line_part``). The prints are held since before that was read
    (``archive_write_scope.lock_order_prints``), so no defect came between the reading and this."""
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return
    rows, gone = _rows(ctx), gone_by_line_part(ctx)
    more = {key: pieces - before.get(key, 0) for key, pieces in gone.items() if pieces > before.get(key, 0)}
    _write(ctx, {row_id: rows[row_id].taken + pieces for row_id, pieces in prints_giving(ctx, more).items()})
    if sum(gone.values()) > sum(row.taken for row in rows.values()):
        # Goods from before m338: they may be of any of the prints, and what was just written of these too.
        _remember(ctx, rows)
    await db.flush()


def _write(ctx: OrderContext, taken: Mapping[int, int]) -> None:
    """``print_archive_parts.id → taken`` from now on, and of what products."""
    rows = _rows(ctx)
    for row_id, pieces in taken.items():
        rows[row_id].taken = pieces
    _remember(ctx, [row_id for row_id, pieces in taken.items() if pieces])


def _remember(ctx: OrderContext, row_ids: Iterable[int]) -> None:
    """Whose these objects of the finished prints are."""
    rows = _rows(ctx)
    whose = {archive.id: ctx.claiming(archive) for archive in ctx.archives if archive.status == "completed"}
    for row in map(rows.__getitem__, row_ids):
        if products := whose.get(row.archive_id):
            row.taken_for = products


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
    if ctx is None:
        return True
    if (now := _after(ctx, change(ctx), archive_ids)) != {}:
        await lock_order_prints(db, project_id, wait=False)
        ctx = await load_order_context(db, project_id)
        if (now := _after(ctx, change(ctx), archive_ids)) is None:
            return False
    stay = {archive.id for archive in change(ctx).archives}
    leaving = [row for row in _rows(ctx).values() if row.archive_id not in stay]
    nobodys = _nobodys(ctx)
    _write(ctx, now)
    for row in leaving:
        row.used += nobodys.get(row.id, 0)
        row.taken_for = None
    await db.flush()
    return True


def _nobodys(ctx: OrderContext) -> dict[int, int]:
    """``print_archive_parts.id → taken`` of an object no product of the order has a part for any more: the part was
    deleted, and the books of the order do not name its pieces. They are in what was received all the same."""
    objects = ctx.objects_of_rows()
    return {row_id: row.taken for row_id, row in _rows(ctx).items() if row.taken and objects[row_id] is None}


def _nobodys_of_line(ctx: OrderContext, line_id: int) -> set[int]:
    """Of those (:func:`_nobodys`) the ones only this line can have received or given: no other line of the order has
    a product they may be of. Where that is not known, they wait for the print or the order to go."""
    line_product = {line.id: line.product_id for line in ctx.lines}
    stay = {product_id for some_id, product_id in line_product.items() if some_id != line_id}
    homes = {archive.id: line_product.get(archive.project_line_id) for archive in ctx.archives}
    rows, only = _rows(ctx), set()
    for row_id in _nobodys(ctx):
        products = {*(rows[row_id].taken_for or ()), homes[rows[row_id].archive_id]} - {None}
        if products and products.isdisjoint(stay):
            only.add(row_id)
    return only


def _after(ctx: OrderContext, then: OrderContext, archive_ids: Collection[int]) -> dict[int, int] | None:
    """``print_archive_parts.id → taken`` of the rows that say something else once the order is ``then``; None –
    it would be left with goods no print answers for. A print that stays where it is may answer for another
    object then: two products' parts are one by a print of both."""
    stands, stood = then.objects_of_rows(), ctx.objects_of_rows()
    gone = gone_by_line_part(then)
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
            # Its product has no such part any more (:func:`_nobodys`): there is nobody to ask.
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


async def repoint_product(db: AsyncSession, from_id: int, to_id: int | None) -> None:
    """A product goes: what was taken for it was for the one it became (``product_merge``), or for nobody – the next
    product may get its number. The prints are held as every writer of their rows holds them, and not waited for
    (``product_gate.ProductBusy``): the caller has everything of the product already."""
    row = PrintArchivePart
    named = select(row.archive_id, row.taken_for).where(cast(row.taken_for, Text).contains(str(from_id)))
    prints = sorted({print_id for print_id, whose in await db.execute(named) if from_id in (whose or ())})
    await lock_nowait(db, PrintArchive.__table__, prints, key_share=True)
    for start in range(0, len(prints), IN_CHUNK):
        rows = select(row).where(row.archive_id.in_(prints[start : start + IN_CHUNK]))
        for some in await db.scalars(rows.execution_options(populate_existing=True)):
            if from_id in (some.taken_for or ()):
                some.taken_for = sorted({*some.taken_for, to_id} - {from_id, None}) or None
    await db.flush()


async def keep_used(db: AsyncSession, project_id: int, line_id: int | None = None) -> None:
    """Before an order, or one line of it, is deleted: what it received of its prints or gave to free
    stock is written on them. The books know it by the line, and go with it – the prints would look
    like ones nobody has counted. When the order goes, so does all that was taken of its prints.

    The prints are held before they are read: a 3MF that lands meanwhile makes their rows anew.
    Whoever holds one of them waits for nothing of ours – it is in an order whose row we hold."""
    prints = select(PrintArchive.id).where(PrintArchive.project_id == project_id).order_by(PrintArchive.id)
    await db.execute(prints.with_for_update())
    await fresh_parts(db, project_id)
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return
    rows = _rows(ctx)
    goes = set(rows) if line_id is None else _nobodys_of_line(ctx, line_id)
    for row_id, (pieces, taken) in used_of_prints(ctx, line_id).items():
        rows[row_id].used += pieces
        rows[row_id].taken -= taken
    for row_id, row in rows.items():
        if row_id in goes:
            row.used += row.taken
            row.taken = 0
        if line_id is None:
            row.taken_for = None
    await db.flush()
