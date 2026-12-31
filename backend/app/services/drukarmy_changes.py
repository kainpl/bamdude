"""What DrukArmy changed in a request's list of files, and what of it goes into its order (spec drukarmy-files, §3).

A window compares the list just read with the one the order is made of, change by change, and says what the ticked ones
would do. A press makes them in one transaction: in the product (``drukarmy_catalog.follow``), in the counts of the
order's line, in the take's own list, with one word in the journal. The rest stays as it is and is not told of again.

- A window shows one state: of the list (``digest``), and of the order with its product (``base``). A press made on
  another one is refused, and the window reads anew. The press asks DrukArmy itself.
- What the ticks would do is worked out by doing it, in a transaction that is taken back.
- A count of the line that its person changed is theirs: it is offered without a tick, and ticked it is the list's.
- A line whose goods have moved is made of what they were made of, and takes nothing. The last part cannot go: an
  order that has nothing to print never closes.

The list read for a window stays in this process for ten minutes, so that a tick asks nobody. Its links are signed:
they go neither into the database nor into an answer.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NoReturn

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.core.permissions import Permission
from backend.app.i18n import current_language
from backend.app.models.drukarmy import DrukArmyTake, DrukArmyVariant
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyContentsChange,
    DrukArmyFileChange,
    DrukArmyFileChanges,
    DrukArmyFileChoice,
    DrukArmyFileResult,
    DrukArmyMovedLine,
    DrukArmyParamsChange,
    DrukArmySurplus,
)
from backend.app.schemas.product import PartPrintParams
from backend.app.services import (
    combination_gate,
    drukarmy_catalog,
    drukarmy_files,
    drukarmy_folders,
    drukarmy_lists,
    drukarmy_sync,
    drukarmy_takes,
    drukarmy_unpack,
    finished_stock,
    line_counts,
    order_fulfilment,
    order_journal,
)
from backend.app.services.drukarmy_catalog import Followed, Known
from backend.app.services.drukarmy_connection import _refusal
from backend.app.services.drukarmy_files import file_runtime
from backend.app.services.drukarmy_lists import Change
from backend.app.services.drukarmy_takes import Read
from backend.app.services.finished_stock import FinishedStockError
from backend.app.services.library_folder_access import FolderActor
from backend.app.services.line_composition import standard_per
from backend.app.services.line_config import LineConfigError
from backend.app.services.order_metrics import LineFigures, attribute, load_order_context
from backend.app.services.part_stock import PartStockError
from backend.app.services.product_gate import ProductBusy, product_gate

logger = logging.getLogger(__name__)

_KEPT_FOR = timedelta(minutes=10)
#: The lists of the windows that are open: a take → what was read for it, and when.
_READ: dict[int, tuple[Read, datetime]] = {}


def forget() -> None:
    """No window is open any more."""
    _READ.clear()


def _keep(take_id: int, read: Read) -> None:
    now = drukarmy_takes._now()
    for number in [number for number, (_, at) in _READ.items() if not _is_fresh(at, now)]:
        del _READ[number]
    _READ[take_id] = (read, now)


def _kept(take_id: int) -> Read:
    read, at = _READ.get(take_id, (None, datetime.min))
    if read is None or not _is_fresh(at, drukarmy_takes._now()):
        _refuse_changed()
    return read


def _is_fresh(at: datetime, now: datetime) -> bool:
    return timedelta(0) <= now - at < _KEPT_FOR


# --- The doors -------------------------------------------------------------------------------


async def read(db: AsyncSession, user: User, project_id: int) -> DrukArmyFileChanges:
    """Ask DrukArmy for the list, and say how it differs from the order and what the offered ticks would do."""
    take_id = await drukarmy_takes.own_take(db, user, project_id)
    now, asked_at = await drukarmy_takes.read_now(db, user, take_id)
    async with drukarmy_takes.making():
        await db.commit()
        await drukarmy_takes.looked_at(db, project_id, now, asked_at)
        _keep(take_id, now)
        return await _try(project_id, now, user, None)


async def preview(db: AsyncSession, user: User, project_id: int, choice: DrukArmyFileChoice) -> DrukArmyFileResult:
    """What the ticks would do, by the list the window was opened with. Asks nobody, writes nothing."""
    take_id = (await drukarmy_takes.taken_by(db, user.id, project_id)).da_id
    await db.commit()
    async with drukarmy_takes.making():
        return (await _try(project_id, _kept(take_id), user, choice)).result


async def apply(
    db: AsyncSession,
    actor: FolderActor,
    project_id: int,
    choice: DrukArmyFileChoice,
    *,
    authority: Any,
    may_move_stock: bool,
) -> None:
    """Make the ticked changes, all of them or none; what came into the list is loaded after it, with ``authority`` –
    the person's. No tick at all says that the order stays as it is."""
    take_id = await drukarmy_takes.own_take(db, actor.user, project_id)
    now, asked_at = await drukarmy_takes.read_now(db, actor.user, take_id)
    async with drukarmy_takes.making():
        await db.commit()
        await drukarmy_takes.looked_at(db, project_id, now, asked_at)
        _keep(take_id, now)
        job = None
        try:
            with _refusals():
                window = await _open(db, project_id, now)
                ticked = window.chosen(choice)
                followed = window.order
                if ticked:
                    if any(one.kind == "added" for one in ticked):
                        await drukarmy_folders.check(db, actor)
                    followed = await _carry_out(db, window, ticked, actor.user, may_move_stock=may_move_stock)
                done = {one.id for one in ticked}
                left = {one.id for one in window.found} - done
                row, of = window.row, window.da_product_id
                await drukarmy_takes.follow_list(db, row, of, followed, now.files, ticked=done, left=left)
                if followed.loads:
                    job = await drukarmy_takes.to_load(db, actor, authority, row, of, followed.loads, now.facts)
                await db.commit()
        except BaseException:
            await db.rollback()
            raise
        await drukarmy_files.retag(db, of)
        if job is not None:
            file_runtime.submit(job)
    if ticked:
        drukarmy_unpack.runtime.wake()
        logger.info("DrukArmy: order %s follows its list by %s of %s changes", project_id, len(done), len(window.found))


# --- An order beside the list ------------------------------------------------------------------


@dataclass(frozen=True)
class _Window:
    """An order, with its product, beside a list just read."""

    row: DrukArmyTake
    line: ProjectLine
    read: Read
    da_product_id: int
    set_key: str  # of its variant; "" – none
    known: Known
    order: Followed  # the list it is made of
    found: list[Change]
    kit: dict[int, int]  # how many of each part a unit of the line takes
    asked: dict[int, int]  # and how many the order's list asks for
    moved: bool

    @property
    def digest(self) -> str:
        return drukarmy_lists.digest(self.found)

    @property
    def base(self) -> str:
        """The order and the product, as far as what the ticks do depends on them."""
        parts = [
            (part.id, standard_per(part), part.ignored, sorted((of.option_id, of.qty) for of in part.option_links))
            for _, part in sorted(self.known.parts.items())
        ]
        line = (self.line.id, self.line.quantity, len(self.line.composition_revisions or []), sorted(self.kit.items()))
        made_of = (sorted(self.order.files.items()), sorted(_versions(self.order).items()), self.set_key)
        return drukarmy_lists.mark((line, self.moved, parts, made_of))

    # --- the ticks ---
    def offered(self) -> list[Change]:
        """What a tick stands at when the window opens."""
        if self.moved:
            return []
        ticked = [one for one in self.found if one.kind != "removed" and self.ours(one) is None]
        for one in self.found:
            if one.kind == "removed" and not self._takes_the_last([*ticked, one]):
                ticked.append(one)
        return self._in_order(one.id for one in ticked)

    def chosen(self, choice: DrukArmyFileChoice) -> list[Change]:
        ticked = self._in_order(choice.ticked)
        shown = (choice.digest, choice.base) == (self.digest, self.base)
        if not shown or len(ticked) != len(set(choice.ticked)):
            _refuse_changed()
        if ticked and self.moved:
            _refuse_moved()
        if self._takes_the_last(ticked):
            raise _refusal(409, "drukarmy_last_part", "Nothing to print would be left in this order.")
        return ticked

    def _in_order(self, ids: Iterable[str]) -> list[Change]:
        ids = set(ids)
        return [one for one in self.found if one.id in ids]

    def ours(self, change: Change) -> int | None:
        """How many of the part the line takes by its person's own word; None – as the list has it."""
        if self._taken_out(change) is not None:
            return 0
        if change.kind != "count" or (about := self._about(change)) is None:
            return None
        has = self.kit.get(about, 0)
        return None if has in (self.asked.get(about, 0), self._asks([change]).get(about, 0)) else has

    def exact(self, ticked: Sequence[Change]) -> set[int]:
        """The parts whose count was ticked: it is the list's then, whatever it was here."""
        about = [self._about(one) if one.kind == "count" else self._taken_out(one) for one in ticked]
        return {part for part in about if part is not None}

    def _taken_out(self, change: Change) -> int | None:
        """The part an added model is here already, as an object of a ready 3MF, when its person took it out of the
        line: by itself it does not come back."""
        if change.kind != "added":
            return None
        gone = {one.file_id for one in self.found if one.kind == "removed"}
        listed = [number for number, qty in self.order.files.items() if qty and number in self.known.rows]
        models = {self.known.rows[number].part_id for number in listed if number not in gone}
        out = {number for number, qty in self.asked.items() if qty and not self.kit.get(number)} - models
        return self.known.object_called(change.file_id, change.made_as[1], _versions(self.order), out)

    def _about(self, change: Change) -> int | None:
        """The part a count is of; None – of several, or of none."""
        then = self._asks([change])
        parts = [part for part in self.asked.keys() | then.keys() if self.asked.get(part) != then.get(part)]
        return parts[0] if len(parts) == 1 else None

    def _asks(self, ticked: Sequence[Change]) -> dict[int, int]:
        """What the files known here ask for, with these changes in."""
        files = dict(self.order.files)
        for one in ticked:
            if one.file_id is not None and one.kind in ("added", "removed", "count"):
                files[one.file_id] = one.now or 0
        return self.known.asked(files.items(), _versions(self.order))

    def _takes_the_last(self, ticked: Sequence[Change]) -> bool:
        return self._leaves_a_part([]) and not self._leaves_a_part(ticked)

    def _leaves_a_part(self, ticked: Sequence[Change]) -> bool:
        """Whether something is left to print. What comes in is not known by its parts yet, and is something."""
        models = {(file.created_at, file.da_name) for file in self.read.files if file.printable}
        if any(one.kind == "contents" or (one.kind == "added" and one.made_as in models) for one in ticked):
            return True
        kit = {**self.kit, **line_counts.by_list(self.kit, self.asked, self._asks(ticked), self.exact(ticked))}
        parts = [self.known.parts.get(number) for number, count in kit.items() if count]
        return any(part is None or (part.kind == "printed" and not part.ignored) for part in parts)

    # --- what is said of it ---
    def told(self, ticked: Sequence[Change]) -> DrukArmyFileChanges:
        on = {one.id for one in ticked}
        return DrukArmyFileChanges(
            digest=self.digest,
            base=self.base,
            changes=[
                DrukArmyFileChange(
                    id=one.id,
                    kind=one.kind,
                    name=one.name,
                    **self._sides(one),
                    ours=self.ours(one),
                    ticked=one.id in on,
                    locked="last_part" if one.kind == "removed" and one.id not in on and not self.moved else None,
                )
                for one in self.found
            ],
            moved=self._moved_line() if self.moved else None,
        )

    def _sides(self, change: Change) -> dict[str, Any]:
        match change.kind:
            case "params":
                was, now = map(PartPrintParams.read, drukarmy_lists.differing(change.was, change.now))
                return {"params": DrukArmyParamsChange(was=was, now=now)}
            case "contents":
                return {"contents": DrukArmyContentsChange(was=change.was, now=change.now)}
            case "added":
                file = next(one for one in self.read.files if (one.created_at, one.da_name) == change.made_as)
                params = DrukArmyParamsChange(was=None, now=PartPrintParams.read(file.params))
                return {"was": None, "now": change.now, "params": params}
        return {"was": change.was, "now": change.now}

    def _moved_line(self) -> DrukArmyMovedLine:
        issued, ready = self.line.issued or 0, finished_stock.held_units(self.line)
        return DrukArmyMovedLine(
            issued=issued,
            ready=ready,
            left=max(0, self.line.quantity - issued - ready),
            open=self.read.facts.request_state == "confirmed",
        )

    def entry(self, ticked: Sequence[Change], followed: Followed) -> dict[str, Any]:
        """The word in the order's journal."""
        added = iter(row.library_name for row, _ in followed.loads)
        said = []
        for one in ticked:
            was, now = drukarmy_lists.differing(one.was, one.now) if one.kind == "params" else (one.was, one.now)
            name = next(added) if one.kind == "added" else one.name
            said.append({"kind": one.kind, "name": name, "was": was, "now": now})
        return {"changes": said}


def _versions(order: Followed) -> dict[int, str]:
    """The ready 3MFs the order has by their parts."""
    return {number: said["at"] for number, said in order.contents.items() if said["is"] == "parts"}


async def _open(db: AsyncSession, project_id: int, read: Read) -> _Window:
    """The order and its product, for this transaction alone. Refuses one that follows no list."""
    known = await _known(db, await drukarmy_takes.of_order(db, project_id))
    await db.commit()
    # The gate, the order, then the rest: the order in which everybody waits.
    await product_gate(db, [known.product_id])
    await order_fulfilment.lock_order(db, project_id)
    row, held = await drukarmy_takes.of_order(db, project_id), known.product_id
    if not await drukarmy_takes.follows_list(db, row, read.facts):
        drukarmy_takes.refuse_nothing_left()
    known, line = await _known(db, row), await db.get(ProjectLine, row.line_id, populate_existing=True)
    if known.product_id != held:
        raise ProductBusy("products")
    if line is None or line.mode != "product" or line.product_id != held:
        drukarmy_takes.refuse_nothing_left()
    of = await drukarmy_takes.code_id(db, row)
    variant = await db.get(DrukArmyVariant, row.da_variant_id) if row.da_variant_id else None
    contents = {int(number): dict(said) for number, said in (row.contents or {}).items()}
    order = Followed([], dict(row.files), contents, list(row.notes or ()))
    kits, _ = await line_counts.kits(db, {line.id: line}, held, list(known.parts.values()))
    return _Window(
        row=row,
        line=line,
        read=read,
        da_product_id=of,
        set_key=(variant.set_key if variant is not None else None) or "",
        known=known,
        order=order,
        found=await drukarmy_takes.differences(db, row, of, read.files),
        kit=kits[line.id],
        asked=known.asked(order.files.items(), _versions(order)),
        moved=line.id in await order_fulfilment.moved_line_ids(db, [line]),
    )


async def _known(db: AsyncSession, row: DrukArmyTake | None) -> Known:
    of = await drukarmy_takes.code_id(db, row)
    known = await drukarmy_catalog.known(db, of) if of is not None else None
    if known is None:
        drukarmy_takes.refuse_nothing_left()
    return known


async def _carry_out(
    db: AsyncSession, window: _Window, ticked: Sequence[Change], user: User, *, may_move_stock: bool
) -> Followed:
    """Make these changes in the product and in the line. Flushes; the take's own list is the caller's."""
    lang, of, exact = current_language(), window.da_product_id, window.exact(ticked)
    followed = await drukarmy_catalog.follow(
        db, window.known, of, window.set_key, window.order, ticked, window.read.files, lang, user.id
    )
    known, line = await drukarmy_catalog.known(db, of), window.line
    now = known.asked(followed.files.items(), _versions(followed))
    edits = line_counts.by_list(window.kit, window.asked, now, exact)
    said, changed = ("drukarmy_files_changed", window.entry(ticked, followed)), set()
    if any(window.kit.get(part, 0) != count for part, count in edits.items()):
        if not may_move_stock and await line_counts.hold_stock(db, [line]):
            raise HTTPException(status_code=403, detail=f"Missing required permissions: {Permission.STOCK_MOVE.value}")
        await line_counts.lock(db, {line: edits})
        changed = await line_counts.write(db, {line: edits}, actor=user, said_as=said)
    if not changed:
        await order_journal.record(db, window.row.project_id, *said, actor=user)
    return followed


# --- What the ticks would do -------------------------------------------------------------------


@dataclass(frozen=True)
class _Stand:
    line: LineFigures
    said: int | None  # the printed number BamDude would send DrukArmy


async def _try(project_id: int, read: Read, user: User, choice: DrukArmyFileChoice | None) -> DrukArmyFileChanges:
    """The window with this choice, or with the ticks it offers: they are carried out, and that is taken back. Under
    :func:`drukarmy_takes.making`, with no transaction open."""
    async with database.async_session() as db:
        try:
            with _refusals():
                before = await _stand(db, project_id)
                db.expunge_all()  # what is read again is read anew
                window = await _open(db, project_id, read)
                ticked = window.offered() if choice is None else window.chosen(choice)
                shown = window.told(ticked)  # before anything is written
            if choice is None and (window.moved or not window.found):
                return shown
            after = before
            try:
                with _refusals():
                    if ticked:
                        await _carry_out(db, window, ticked, user, may_move_stock=True)
                        await db.flush()
                        db.expunge_all()
                        after = await _stand(db, project_id)
            except HTTPException:
                if choice is None:
                    return shown  # the changes are there to be seen, and to be left as they are
                raise
            return shown.model_copy(update={"result": _result(before, after)})
        finally:
            await db.rollback()


async def _stand(db: AsyncSession, project_id: int) -> _Stand:
    """The order as its page and the sync count it."""
    row, ctx = await drukarmy_takes.of_order(db, project_id), await load_order_context(db, project_id)
    lines = attribute(ctx)[0] if ctx is not None else {}
    if row is None or row.line_id not in lines:
        drukarmy_takes.refuse_nothing_left()
    said = await drukarmy_sync.would_say(db, row, {number: line.covered_units for number, line in lines.items()})
    return _Stand(lines[row.line_id], said)


def _result(before: _Stand, after: _Stand) -> DrukArmyFileResult:
    units, line = before.line.covered_units, after.line
    had = {part.part_id: part.surplus for part in before.line.parts}
    return DrukArmyFileResult(
        before=units,
        after=line.covered_units,
        printed=after.said if after.said != before.said else None,
        missing=[
            part.name
            for part in line.parts
            if part.per and (part.kept + part.allocated_qty) // part.per + line.from_finished < units
        ],
        surplus=[
            DrukArmySurplus(name=part.name, count=part.surplus)
            for part in line.parts
            if part.surplus > had.get(part.part_id, 0)
        ],
    )


# --- Refusals --------------------------------------------------------------------------------------


@contextmanager
def _refusals() -> Iterator[None]:
    """What the line, the stock or the product refuses, as an answer."""
    try:
        yield
    except line_counts.LineNotChangeable:
        _refuse_moved()
    except (LineConfigError, FinishedStockError) as e:
        raise HTTPException(status_code=e.status, detail=combination_gate.refusal_detail(e)) from e
    except (PartStockError, ProductBusy) as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


def _refuse_changed() -> NoReturn:
    raise _refusal(
        409, "drukarmy_files_changed", "The list of files or the order has changed. Look at the changes again."
    )


def _refuse_moved() -> NoReturn:
    raise _refusal(
        409,
        "drukarmy_line_moved",
        "Units of this order have been made or issued already, so its parts stay as they are.",
    )
