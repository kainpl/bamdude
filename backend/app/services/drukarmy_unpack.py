"""A loaded 3MF of DrukArmy's becomes the parts of its orders (spec drukarmy-files, §2).

A take makes its order before the files are here, and one part of it stands for a whole ready 3MF. Once the taker's
copy has come, the parts that stand on its plates take that part's place: in the product (``drukarmy_catalog.open_up``)
and, in the same transaction, in every active order whose line still has it as it was asked for.

- An order made of a take is of the version its taker's copy has, and of the take's own list. Another person's copy
  may be of another version, or not here yet: that order waits for its own.
- An order made by hand follows the product, while it has as many of the part as the product gives.
- What a person changed stays theirs, and so does a line whose goods have moved: the part for the file stays in it,
  and in the product with 0.

Nothing here talks to DrukArmy: it is a matter of what lies in the library, whoever is connected and whatever is
held after a restore. A pass looks for what waits by itself, so nothing is lost with the process.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.models.drukarmy import DrukArmyProductFile
from backend.app.models.product import ProductPart
from backend.app.models.project_line import ProjectLine
from backend.app.services import (
    drukarmy_catalog,
    drukarmy_files,
    drukarmy_takes,
    line_composition,
    line_config,
    line_counts,
    order_fulfilment,
    order_part_removal,
    part_delete,
)
from backend.app.services.drukarmy_catalog import Known, OpenedUp
from backend.app.services.drukarmy_files import Here
from backend.app.services.drukarmy_lists import version_key
from backend.app.services.drukarmy_takes import Listing
from backend.app.services.finished_stock import FinishedStockError
from backend.app.services.library_file_preparation import plate_objects
from backend.app.services.part_stock import PartStockError
from backend.app.services.product_gate import ProductBusy, lock_part_edit, product_gate

logger = logging.getLogger(__name__)

_EVERY = 10 * 60.0
_BUSY = 30.0  # a product or its orders were being changed just then

#: Why an order's line does not take other counts now; tried again with the next pass.
_NOT_NOW = (
    HTTPException,
    line_config.LineConfigError,
    line_counts.LineNotChangeable,
    FinishedStockError,
    PartStockError,
)


class Due(NamedTuple):
    """A version of a ready 3MF that is here while the orders of these takes still have the file as one part."""

    file_id: int
    version: str
    takes: list[tuple[Listing, Here]]  # each with its taker's copy


class UnpackRuntime:
    """BamDude's own passes: after every load, at the start and every ten minutes."""

    def __init__(self) -> None:
        self._closed = False
        self._busy = False  # something was being changed just then: the next pass comes soon
        self._woken = asyncio.Event()
        self._turn = asyncio.Lock()  # held while a pass runs
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._closed, self._woken, self._turn = False, asyncio.Event(), asyncio.Lock()
        self._woken.set()
        self._task = asyncio.create_task(self._run(), name="drukarmy-unpack")

    def wake(self) -> None:
        """There may be something to do. Not started, or closed, the next start finds it."""
        self._woken.set()

    def close_admission(self) -> None:
        """No other file is begun until the process starts anew."""
        self._closed = True

    async def quiesce_for_restore(self, timeout: float = 30.0) -> bool:
        """Wait for the file being taken apart. False – it is still going."""
        self.close_admission()
        try:
            async with asyncio.timeout(timeout), self._turn:
                return True
        except TimeoutError:
            return False

    async def stop(self) -> None:
        """What is cut off is a transaction that comes to nothing, and the next start does it."""
        self.close_admission()
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=5)
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                async with asyncio.timeout(_BUSY if self._busy else _EVERY):
                    await self._woken.wait()
            except TimeoutError:
                pass
            self._woken.clear()
            try:
                async with self._turn:
                    await self.pass_once()
            except Exception:
                logger.exception("DrukArmy: a pass over the loaded 3MFs failed")

    async def pass_once(self) -> int:
        """Take apart what is here; how many files."""
        done, self._busy = 0, False
        if self._closed:
            return done
        async with database.async_session() as db:
            waiting = _due(*await _waiting(db))
        for due in waiting:
            if self._closed:
                break
            try:
                done += await _settle(due)
            except ProductBusy:
                self._busy = True
            except Exception:  # the other files do not wait for it
                logger.exception("DrukArmy: 3MF %s was not taken apart", due.file_id)
        return done


runtime = UnpackRuntime()


# --- What waits ------------------------------------------------------------------------------


async def _waiting(db: AsyncSession) -> tuple[list[Listing], dict[tuple[int, int], Here]]:
    """The lists the active orders are made of, and which of their ready 3MFs are here: (file, person) → copy."""
    lists = await drukarmy_takes.listings(db)
    sets = await drukarmy_catalog.sets_among(db, {number for listing in lists for number in listing.files})
    return lists, await drukarmy_files.here(db, sets)


def _due(lists: Iterable[Listing], here: Mapping[tuple[int, int], Here]) -> list[Due]:
    """The newest version first: the product is of that one."""
    found: dict[tuple[str, int], list[tuple[Listing, Here]]] = defaultdict(list)
    for listing in lists:
        for number in listing.files:
            if (copy := here.get((number, listing.user_id))) is None:
                continue
            version, said = version_key(copy.updated_at), listing.contents.get(number)
            if said is None or said["is"] == "waits" or (said["is"] == "unread" and said["at"] != version):
                found[version, number].append((listing, copy))
    return [Due(number, version, found[version, number]) for version, number in sorted(found, reverse=True)]


# --- One file ----------------------------------------------------------------------------------


async def _settle(due: Due) -> bool:
    """Whether the file is taken apart now. ``ProductBusy`` – not this time."""
    if not await _is_read(due):
        return False
    async with drukarmy_takes.making(), database.async_session() as db:
        done = await _open(db, due.file_id, due.version)
        await db.commit()
    return done


async def _is_read(due: Due) -> bool:
    """What the version holds is known, or is read now: from a copy loaded before BamDude looked into them. A disk
    that is away says nothing, and the next pass asks it again."""
    async with database.async_session() as db:
        row = await drukarmy_catalog.file(db, due.file_id)
        if row is None or drukarmy_catalog.held_in(row, due.version) is not None:
            return row is not None
    for listing, copy in due.takes:
        try:
            held = await asyncio.to_thread(plate_objects, _path_of(copy))
        except OSError as e:
            logger.info("DrukArmy: 3MF %s cannot be read now: %s", due.file_id, type(e).__name__)
            continue
        async with database.async_session() as db:
            if (await drukarmy_files.here(db, [due.file_id])).get((due.file_id, listing.user_id)) != copy:
                continue  # it is another file by now
            await drukarmy_catalog.keep_contents(db, due.file_id, due.version, held)
            await db.commit()
        return True
    return False


def _path_of(copy: Here) -> Path:
    from backend.app.api.routes.library import to_absolute_path

    return to_absolute_path(copy.path) or Path(copy.path)


async def _open(db: AsyncSession, file_id: int, version: str) -> bool:
    """The product and its orders, in one transaction of the caller's."""
    row = await drukarmy_catalog.file(db, file_id)
    known = await drukarmy_catalog.known(db, row.da_product_id) if row is not None else None
    if known is not None:
        # The gate, the orders, then the rest: the order in which everybody waits.
        product_id = known.product_id
        await db.commit()
        await product_gate(db, [product_id])
        row = await drukarmy_catalog.file(db, file_id)
        known = await drukarmy_catalog.known(db, row.da_product_id) if row is not None else None
        if known is None or known.product_id != product_id:
            raise ProductBusy("products")
    whole = drukarmy_catalog.stands_for(row, known.parts) if known is not None else None
    if whole is not None:
        await order_part_removal.lock_holding_orders(db, whole)
    lists, here = await _waiting(db)
    takes = [
        listing
        for due in _due(lists, here)
        if (due.file_id, due.version) == (file_id, version)
        for listing, _ in due.takes
    ]
    if row is None or not takes:
        return False
    if not drukarmy_catalog.held_in(row, version):
        for listing in takes:
            await drukarmy_takes.opened(db, listing.take_id, file_id, version, "unread")
        return False

    holding = await order_part_removal.lines_wanting(db, whole) if whole is not None else []
    lines = {wanting.line.id: wanting.line for wanting in holding if wanting.line.mode == "product"}
    follows = whole is not None and whole.id not in {of.part_id for of in known.objects[file_id].values()}
    kits, before = await _kits(db, lines, known)
    opened = await drukarmy_catalog.open_up(db, file_id, version)
    if opened is None or opened.changed:
        for listing in takes:
            await drukarmy_takes.opened(db, listing.take_id, file_id, version, "changed")
        return True
    known = await drukarmy_catalog.known(db, row.da_product_id)
    _, after = await _kits(db, lines, known)
    moved = await order_fulfilment.moved_line_ids(db, list(lines.values()))

    edits: dict[int, dict[int, int]] = {}
    became: dict[int, str] = {}
    for listing in takes:
        was = known.asked(listing.files.items(), listing.versions)
        now = known.asked(listing.files.items(), {**listing.versions, file_id: version})
        kit = kits.get(listing.line_id)
        if kit is None or kit[whole.id] != was.get(whole.id):
            became[listing.take_id] = "changed"
        elif listing.line_id in moved:
            became[listing.take_id] = "moved"
        else:
            became[listing.take_id] = "parts"
            edits[listing.line_id] = _by_list(kit, was, now)
    theirs = {listing.line_id for listing in lists if file_id in listing.files}
    for line_id in lines.keys() - theirs - moved if follows else ():
        if kits[line_id][whole.id] == before[line_id].get(whole.id):
            edits[line_id] = _by_product(kits[line_id], before[line_id], after[line_id])
    refused = await _write(db, {lines[line_id]: counts for line_id, counts in edits.items()}, kits, opened, known, row)
    for listing in takes:
        if became[listing.take_id] == "parts" and listing.project_id in refused:
            del became[listing.take_id]  # it waits
            continue
        notes = opened.notes.get(listing.set_key, ())
        await drukarmy_takes.opened(
            db, listing.take_id, file_id, version, became[listing.take_id], name=row.library_name, notes=notes
        )
    if opened.placeholder_id is not None:
        await _drop(db, known.parts[opened.placeholder_id])
    return bool(became)


async def _kits(
    db: AsyncSession, lines: Mapping[int, ProjectLine], known: Known
) -> tuple[dict[int, dict[int, int]], dict[int, dict[int, int]]]:
    """What a unit of each line takes, and what it would by the product alone: line → part → count."""
    parts, product_id = list(known.parts.values()), known.product_id
    kits = await line_composition.compositions_for_lines(db, list(lines.values()), {product_id: parts})
    configs = await line_config.load_line_configs(db, list(lines))
    defaults = (await line_composition.default_options(db, [product_id])).get(product_id, {})
    standard = {
        line_id: line_composition.line_composition(
            parts, "product", line_composition.LineConfig(configs[line_id].choices, {}), defaults
        )
        for line_id in lines
    }
    return tuple(
        {line_id: {part.id: per for part, per in kit} for line_id, kit in of.items()} for of in (kits, standard)
    )


def _by_list(kit: Mapping[int, int], was: Mapping[int, int], now: Mapping[int, int]) -> dict[int, int]:
    """A line made of a list that asked ``was`` and asks ``now``: a count its person changed moves by the difference."""
    edits = {}
    for part_id in was.keys() | now.keys():
        old, new, has = was.get(part_id, 0), now.get(part_id, 0), kit.get(part_id, 0)
        if old != new:
            edits[part_id] = new if part_id not in was else min(max(0, has + new - old), line_config.MAX_COUNT)
    return edits


def _by_product(kit: Mapping[int, int], was: Mapping[int, int], now: Mapping[int, int]) -> dict[int, int]:
    """A line nobody took follows the product where it had the product's count."""
    return {
        part_id: now.get(part_id, 0)
        for part_id in was.keys() | now.keys()
        if was.get(part_id, 0) != now.get(part_id, 0) and kit.get(part_id, 0) == was.get(part_id, 0)
    }


async def _write(
    db: AsyncSession,
    edits: Mapping[ProjectLine, Mapping[int, int]],
    kits: Mapping[int, Mapping[int, int]],
    opened: OpenedUp,
    known: Known,
    row: DrukArmyProductFile,
) -> set[int]:
    """Change the lines, with a word in the journal of each order. The orders that take no change now."""
    await line_counts.lock(db, edits)
    orders: dict[int, dict[ProjectLine, Mapping[int, int]]] = defaultdict(dict)
    for line in sorted(edits, key=lambda line: line.id):
        orders[line.project_id][line] = edits[line]
    refused = set()
    for project_id, lines in sorted(orders.items()):
        first = min(lines, key=lambda line: line.id)
        kit = {**kits[first.id], **lines[first]}
        parts = [[known.parts[part_id].name, kit[part_id]] for part_id in opened.parts.values() if kit.get(part_id)]
        said = ("drukarmy_opened_up", {"file": row.library_name, "parts": parts})
        try:
            async with db.begin_nested():
                await line_counts.write(db, lines, actor=None, said_as=said)
        except _NOT_NOW as e:
            logger.info("DrukArmy: order %s keeps 3MF %s as one part for now: %s", project_id, row.id, e)
            refused.add(project_id)
    return refused


async def _drop(db: AsyncSession, part: ProductPart) -> None:
    """The part that stood for the file, unless somebody has it still."""
    if await order_part_removal.is_held(db, part):
        return
    await lock_part_edit(db, part.product_id, [part.id])
    await part_delete.delete_part(db, part)
