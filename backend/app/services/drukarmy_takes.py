"""Taking a DrukArmy request, and the order made of it (spec drukarmy-orders, §3).

The one writer of ``drukarmy_takes``.

A take is sent once. The press first writes its intent: a row without a number, holding the numbers of
the takes the person already has for the request. The database lets one stand per person and request.
When the answer is lost, the take is looked for among the person's takes – what is not among those
numbers is the new one – and nothing is sent again before that look. Only a press closes an intent:
reading the strip closed it once, and the next press, which found nothing open, took it all again.

An answer may be lost after BamDude too, and the page that waited for it reloaded or left for another
device. So a press names the takes its person was told of: what they have besides is told, not added to.

What is taken stays taken. Everything after it, from reading the take to the order's line, may fail and
be tried again: the take has its number and no order then, and :func:`unordered` offers it. The order
is made of the take and its file list, never of the request's card: DrukArmy stops showing one that
needs nobody else.

A take is not for ever: its person corrects it, ships it, gives it back or takes the request once more,
here or on DrukArmy's site. A take that is over stands in nobody's way, and what became of the one an
order was made of is read (:func:`read`) and told; the order's line and status stay a person's to change.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime, time, timezone
from typing import Any, NoReturn

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.i18n import current_language
from backend.app.models.customer import Customer
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyTake, DrukArmyVariant
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyOption,
    DrukArmyOrder,
    DrukArmyOrderFile,
    DrukArmyOrderIn,
    DrukArmyOrderTake,
    DrukArmyOwnTake,
    DrukArmyTakeOut,
    DrukArmyUnorderedTake,
)
from backend.app.schemas.product import PartPrintParams
from backend.app.schemas.project import BatchProductLineIn, BatchStockIn
from backend.app.services import (
    combination_gate,
    drukarmy,
    drukarmy_catalog,
    drukarmy_connection,
    drukarmy_files,
    drukarmy_folders,
    finished_stock,
    line_intake,
    order_journal,
    part_stock,
)
from backend.app.services.drukarmy_connection import _refusal, ask
from backend.app.services.drukarmy_files import Job, file_runtime
from backend.app.services.drukarmy_reading import (
    SpecFile,
    TakeFacts,
    card_infill,
    card_pictures,
    in_language,
    shared_material,
    spec_files,
    take_facts,
    variant_name,
)
from backend.app.services.library_folder_access import FolderActor
from backend.app.services.product_gate import ProductBusy

logger = logging.getLogger(__name__)

_REQUEST_PAGE = "https://app.drukarmy.org.ua/print-tasks/{}"
_CUSTOMER_NAMES = {"uk": "ДрукАрмія", "en": "PrintArmy"}
_CUSTOMER_SETTING = "drukarmy_customer_id"
_PRIORITIES = {"low": "low", "high": "high", "urgent": "urgent"}  # their medium is our normal
_OVER = ("cancelled", "fulfilled")

# Who is taking what right now, in this process: (person, request).
_RUNNING: set[tuple[int, int]] = set()
# Orders are made one by one: two takes of one product would make its folder twice.
_MAKING: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _making() -> asyncio.Lock:
    return _MAKING.setdefault(asyncio.get_running_loop(), asyncio.Lock())


# --- Taking ------------------------------------------------------------------------------


async def take(
    db: AsyncSession,
    actor: FolderActor,
    request_id: int,
    quantity: int,
    wish: DrukArmyOrderIn,
    *,
    known: Iterable[int],
    authority: Any,
    from_stock: bool,
) -> DrukArmyTakeOut:
    """Take so many of a request, beside the ``known`` takes of it, and make the order. After DrukArmy
    has given it, a failure is a word in the answer and no refusal: the person has it."""
    running = (actor.user.id, request_id)
    if running in _RUNNING:
        _refuse_running()
    _RUNNING.add(running)
    try:
        number = await _take(db, actor, request_id, quantity, frozenset(known))
        if isinstance(number, DrukArmyTakeOut):
            return number
        try:
            project_id = await order(db, actor, number, wish, authority=authority, from_stock=from_stock)
        except Exception as e:
            await db.rollback()
            return DrukArmyTakeOut(state="taken", take_id=number, reason=_why(number, e))
        return DrukArmyTakeOut(state="ordered", take_id=number, project_id=project_id)
    finally:
        _RUNNING.discard(running)


def _refuse_running() -> NoReturn:
    raise _refusal(409, "drukarmy_take_running", "You are already taking this print request.")


def _why(number: int, error: Exception) -> str:
    if not isinstance(error, HTTPException):
        logger.error("DrukArmy: no order was made of take %s", number, exc_info=error)
        error = HTTPException(status_code=500, detail="BamDude could not make the order.")
    detail = error.detail
    return detail["message"] if isinstance(detail, dict) else str(detail)


async def _take(
    db: AsyncSession, actor: FolderActor, request_id: int, quantity: int, known: frozenset[int]
) -> int | DrukArmyTakeOut:
    """The number of the take, or the answer without one."""
    user, user_id = actor.user, actor.user.id
    await drukarmy_folders.check(db, actor)
    account = await _account(db, user)
    shown = await _shown(db, user, request_id=request_id)
    # One left from before: what it made is used, and nothing is sent.
    for intent in await _intents(db, user_id, request_id):
        if (found := await _settle(db, intent, account, shown)) is not None:
            return found
    open_ones = [facts for facts in shown if _is_open(facts)]
    if any(facts.take_id not in known for facts in open_ones):
        orders = await _orders_of(db, open_ones)
        own = [
            DrukArmyOwnTake(take_id=t.take_id, reserved=t.reserved, shipped=t.shipped, project_id=orders.get(t.take_id))
            for t in open_ones
        ]
        return DrukArmyTakeOut(state="already", own=own)

    # The request's smallest batch is a wish: DrukArmy gives less, and makers agree on less with the curator.
    intent = DrukArmyTake(
        request_id=request_id,
        user_id=user_id,
        account_code=account,
        asked=quantity,
        known_ids=[facts.take_id for facts in shown],
    )
    db.add(intent)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        _refuse_running()

    async def send(token: str) -> int | None:
        try:
            return await drukarmy.take(token, request_id, quantity)
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: user %s, request %s: %s", user_id, request_id, e)
            return None

    try:
        _, number = await ask(db, user, send)
    except HTTPException:  # nothing was taken
        await _forget(db, intent.id)
        raise
    if number is None:
        try:
            number = await _made_by(db, intent, await _shown(db, user, request_id=request_id))
        except HTTPException:
            number = None
    if number is None:  # nobody can say whether there is one, and the intent stays
        return DrukArmyTakeOut(state="lost")
    await _found(db, intent.id, number)
    logger.info("DrukArmy: user %s took %s of request %s: take %s", user_id, quantity, request_id, number)
    return number


async def _account(db: AsyncSession, user: User) -> str | None:
    """Whose account it is there; refuses a person without a connection."""
    conn = await drukarmy_connection.load(db, user)
    if not (conn.connected and conn.code):
        conn = await drukarmy_connection.account(db, user)
    return conn.code


async def _shown(
    db: AsyncSession, user: User, *, request_id: int | None = None, archived: bool | None = None
) -> list[TakeFacts]:
    """The person's takes, the newest first. What is no print take is passed over."""
    _, rows = await ask(db, user, lambda token: drukarmy.takes(token, request_id=request_id, archived=archived))
    found = []
    for row in rows:
        try:
            found.append(take_facts(row))
        except drukarmy.DrukArmyError as e:
            logger.debug("DrukArmy: %s", e)
    return found


# --- An intent -----------------------------------------------------------------------------


async def _intents(db: AsyncSession, user_id: int, request_id: int) -> list[DrukArmyTake]:
    query = select(DrukArmyTake).where(
        DrukArmyTake.user_id == user_id, DrukArmyTake.request_id == request_id, DrukArmyTake.da_id.is_(None)
    )
    return list(await db.scalars(query.order_by(DrukArmyTake.id).execution_options(populate_existing=True)))


async def _settle(db: AsyncSession, intent: DrukArmyTake, account: str | None, shown: list[TakeFacts]) -> int | None:
    """Close an intent for the press that comes after it: the take it made is this press's now, or it
    goes. Another account's takes say nothing of it, and its own will be in the strip when it is back."""
    ours = None in (intent.account_code, account) or intent.account_code == account
    number = await _made_by(db, intent, shown) if ours else None
    if number is None:
        await _forget(db, intent.id)
    else:
        await _found(db, intent.id, number)
    return number


async def _made_by(db: AsyncSession, intent: DrukArmyTake, shown: list[TakeFacts]) -> int | None:
    """The take that was not there before the press: the one of the asked quantity, else the newest."""
    known = set(intent.known_ids or ())
    new = [t for t in shown if t.request_id == intent.request_id and t.take_id not in known and t.state not in _OVER]
    recorded = set(await db.scalars(select(DrukArmyTake.da_id).where(DrukArmyTake.da_id.in_([t.take_id for t in new]))))
    new = [t for t in new if t.take_id not in recorded]
    found = next((t for t in new if t.reserved == intent.asked), new[0] if new else None)
    return found.take_id if found else None


async def _found(db: AsyncSession, intent_id: int, number: int) -> None:
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.id == intent_id).values(da_id=number))
    await db.commit()


async def _forget(db: AsyncSession, intent_id: int) -> None:
    await db.execute(delete(DrukArmyTake).where(DrukArmyTake.id == intent_id, DrukArmyTake.da_id.is_(None)))
    await db.commit()


# --- What is taken and has no order -----------------------------------------------------------


async def unordered(db: AsyncSession, user: User) -> list[DrukArmyUnorderedTake]:
    """The person's takes with something left to ship and no live order here, wherever they were taken.
    It only reads: an open intent is the next press's to close."""
    left = [t for t in await _shown(db, user, archived=False) if _is_open(t)]
    ordered = await _orders_of(db, left)
    return [
        DrukArmyUnorderedTake(
            take_id=t.take_id,
            request_id=t.request_id,
            code=t.code,
            name=t.name,
            options=list(t.options),
            reserved=t.reserved,
            shipped=t.shipped,
            minimum=t.minimum,
            deadline=t.deadline,
            materials=list(t.materials.values()),
        )
        for t in left
        if t.take_id not in ordered
    ]


def _is_left(facts: TakeFacts) -> bool:
    return facts.state not in _OVER and facts.reserved > facts.shipped


def _is_open(facts: TakeFacts) -> bool:
    return not facts.archived and _is_left(facts)


async def _orders_of(db: AsyncSession, shown: Iterable[TakeFacts]) -> dict[int, int]:
    """Which of these takes have a live order here: take → order."""
    rows = await db.execute(
        select(DrukArmyTake.da_id, Project.id)
        .join(Project, Project.id == DrukArmyTake.project_id)
        .where(DrukArmyTake.da_id.in_([t.take_id for t in shown]), Project.status != "cancelled")
    )
    return dict(rows.tuples().all())


# --- What becomes of a take ------------------------------------------------------------------


async def refuse(db: AsyncSession, user: User, take_id: int) -> None:
    """Give back what is not shipped of a take. Safe to repeat: whatever DrukArmy answered, the take
    itself tells what became of it."""
    await _same_account(db, user, await _of_take(db, take_id))

    async def send(token: str) -> None:
        try:
            await drukarmy.refuse(token, take_id)
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: take %s: %s", take_id, e)
        except drukarmy.RequestsRefused as e:  # over already, or not there
            if e.reason is not drukarmy.RefusedFor.GONE:
                raise

    await ask(db, user, send)
    facts = await _read_state(db, user, take_id)
    if facts.state == "fulfilled":
        _refuse_nothing_left()
    if facts.state != "cancelled":
        raise _refusal(502, "drukarmy_unreachable", "PrintArmy did not answer. Try again later.")
    logger.info("DrukArmy: user %s gave back take %s of request %s", user.id, take_id, facts.request_id)


async def read(db: AsyncSession, user: User, project_id: int) -> None:
    """Ask DrukArmy how the take of an order stands now, and keep it for whoever reads the order."""
    await _read_state(db, user, await _own_take(db, user, project_id))


async def _read_state(db: AsyncSession, user: User, take_id: int) -> TakeFacts:
    async def state(token: str) -> tuple[datetime, TakeFacts]:
        return _now(), take_facts(await drukarmy.take_by_id(token, take_id))

    _, (asked_at, facts) = await ask(db, user, state)
    # A slow answer never replaces one that was asked for after it, a refusal's above all.
    # A time still to come is a clock that was set back, not a later reading.
    read_at = DrukArmyTake.read_at
    older = or_(read_at.is_(None), read_at <= asked_at, read_at > _now())
    kept = update(DrukArmyTake).where(DrukArmyTake.da_id == take_id, older)
    await db.execute(kept.values(**_standing(facts, asked_at)))
    await db.commit()
    return facts


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _standing(facts: TakeFacts, asked_at: datetime) -> dict[str, Any]:
    """What a take's row keeps of the last reading, and when that reading was asked for."""
    return {
        "da_state": facts.state,
        "reserved": facts.reserved,
        "printed": facts.printed,
        "shipped": facts.shipped,
        "rated": facts.rated,
        "read_at": asked_at,
    }


async def _own_take(db: AsyncSession, user: User, project_id: int) -> int:
    """The number of an order's take, for who took it and with the account it was taken with."""
    user_id = user.id
    row = await _of_order(db, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This order was not made of a PrintArmy request.")
    if row.user_id != user_id:
        raise _refusal(403, "drukarmy_not_yours", "Only the person who took this print request can do this.")
    take_id = row.da_id
    await _same_account(db, user, row)
    return take_id


async def _same_account(db: AsyncSession, user: User, row: DrukArmyTake | None) -> None:
    theirs = row.account_code if row is not None else None
    account = await _account(db, user)
    if theirs is not None and theirs != account:
        raise _refusal(
            409,
            "drukarmy_other_account",
            "This print request was taken with another PrintArmy account. Connect that one first.",
        )


async def _of_take(db: AsyncSession, take_id: int) -> DrukArmyTake | None:
    return await db.scalar(
        select(DrukArmyTake).where(DrukArmyTake.da_id == take_id).execution_options(populate_existing=True)
    )


def _refuse_nothing_left() -> NoReturn:
    raise _refusal(409, "drukarmy_nothing_left", "Nothing is left to print of this PrintArmy take.")


# --- The order ------------------------------------------------------------------------------------


async def order(
    db: AsyncSession, actor: FolderActor, take_id: int, wish: DrukArmyOrderIn, *, authority: Any, from_stock: bool
) -> int:
    """Make the order of a take, whole or not at all; its number. A take that has a live order is
    answered by that one. Its files come after it, with ``authority`` – the person's."""
    account = await _account(db, actor.user)
    _, (facts, files, pictures) = await ask(db, actor.user, lambda token: _read(token, take_id))
    async with _making():
        made = await db.scalar(
            select(Project.id)
            .join(DrukArmyTake, DrukArmyTake.project_id == Project.id)
            .where(DrukArmyTake.da_id == take_id, Project.status != "cancelled")
        )
        await db.commit()
        if made is not None:
            return made
        if not _is_left(facts):
            _refuse_nothing_left()
        try:
            made, job = await _make(db, actor, authority, account, facts, files, pictures, wish, from_stock)
        except line_intake.LineIntakeError as e:
            raise HTTPException(status_code=e.status, detail=combination_gate.refusal_detail(e)) from e
        except (ProductBusy, part_stock.PartStockError, finished_stock.FinishedStockError) as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        await db.commit()
        file_runtime.submit(job)
    logger.info("DrukArmy: order %s was made of take %s", made, take_id)
    return made


async def _read(token: str, take_id: int) -> tuple[TakeFacts, list[SpecFile] | None, tuple[str, ...]]:
    """A take, its files (None – DrukArmy does not show their list any more) and its pictures."""
    facts = take_facts(await drukarmy.take_by_id(token, take_id))

    async def rows() -> list[dict] | None:
        try:
            return await drukarmy.print_specs(token, facts.request_id)
        except drukarmy.RequestsRefused as e:
            if e.reason is not drukarmy.RefusedFor.GONE:
                raise
            return None

    async def card() -> dict[str, Any]:
        """Only a word for the print parameters, and pictures: the order does not wait for it."""
        try:
            return await drukarmy.request_by_key(token, facts.request_key) if facts.request_key else {}
        except drukarmy.DrukArmyError as e:
            logger.info("DrukArmy: the request's card was not read: %s", e)
            return {}

    listed, shown = await asyncio.gather(rows(), card())
    return facts, None if listed is None else spec_files(listed, facts, card_infill(shown)), card_pictures(shown)


async def _make(
    db: AsyncSession,
    actor: FolderActor,
    authority: Any,
    account: str | None,
    facts: TakeFacts,
    files: list[SpecFile] | None,
    pictures: tuple[str, ...],
    wish: DrukArmyOrderIn,
    from_stock: bool,
) -> tuple[int, Job]:
    lang = current_language()
    built = await drukarmy_catalog.build(db, facts, files, lang)
    notes, material = built.notes, wish.material
    job = Job(user_id=actor.user.id, authority=authority)
    if built.files:
        folders = await _folders(db, actor, built.da_product, built.da_variant, facts)
        job, said = await drukarmy_files.plan(db, actor, authority, built.files, folders, built.da_variant)
        notes = [*notes, *said]
    if built.created:
        job = replace(job, product_id=built.product.id, pictures=pictures)
    if material and shared_material(files or (), wish.material_name or material) is None:
        notes = [*notes, {"code": "materials_differ", "ours": wish.material_name or material}]
        material = None

    project = Project(
        name=f"{facts.code} {in_language(facts.name, lang) or ''}".strip()[: Project.name.type.length],
        customer_id=await _customer(db, lang),
        external_id=str(facts.request_id),
        url=_REQUEST_PAGE.format(facts.request_id),
        due_date=datetime.combine(facts.deadline, time()) if facts.deadline else None,
        priority=_PRIORITIES.get(facts.priority or "", "normal"),
        responsible_id=actor.user.id,
    )
    project.lines = []  # before the flush, as ``create_project`` does: a lazy load is refused
    db.add(project)
    await db.flush()
    await order_journal.record(
        db,
        project.id,
        "order_created",
        {"source": "drukarmy", "request_id": facts.request_id},
        actor=actor.user,
    )
    spec = BatchProductLineIn(
        kind="product",
        product_id=built.product.id,
        quantity=facts.reserved - facts.shipped,
        material=material,
        color=wish.color,
        choices=built.choices,
        part_counts=built.part_counts,
        stock="auto" if from_stock else BatchStockIn(from_finished=0, from_kits=0),
    )
    # The request is promised already: what is not sliced yet, the order's plan shows.
    (intake,) = await line_intake.add_lines(db, project, [spec], actor=actor.user, unsliced_ok=True)

    row = await _of_take(db, facts.take_id)
    if row is None:  # taken on the site
        row = DrukArmyTake(da_id=facts.take_id, asked=facts.reserved)
        db.add(row)
    row.request_id, row.request_key = facts.request_id, facts.request_key
    row.user_id, row.account_code = actor.user.id, account
    row.project_id, row.line_id = project.id, intake.line.id
    for name, value in _standing(facts, _now()).items():
        setattr(row, name, value)
    row.agreed, row.correction = facts.reserved, -facts.shipped
    row.da_variant_id = built.da_variant.id if built.da_variant else None
    row.notes = notes
    if files is not None:
        units: dict[int, int] = defaultdict(int)  # one file may be listed twice
        for file, asked in built.files:
            units[file.id] += asked.qty
        row.files = [list(entry) for entry in units.items()]
    await db.flush()
    return project.id, job


async def _folders(
    db: AsyncSession,
    actor: FolderActor,
    da_product: DrukArmyProduct,
    da_variant: DrukArmyVariant | None,
    facts: TakeFacts,
) -> dict[int | None, LibraryFolder]:
    """The product's folder under None, and its variant's."""
    lang = current_language()
    name = drukarmy_folders.folder_name(facts.code, facts.name, lang)
    folders = {None: await drukarmy_folders.place(db, actor, da_product, None, name=name)}
    if da_variant is not None:
        folders[da_variant.id] = await drukarmy_folders.place(
            db, actor, da_product, da_variant, name=name, variant_name=variant_name(facts.options, lang)
        )
    return folders


async def _customer(db: AsyncSession, lang: str) -> int:
    """DrukArmy as a customer, one for the farm: remembered by its number, else known by its name."""
    from backend.app.api.routes.settings import get_setting, set_setting

    chosen = await get_setting(db, _CUSTOMER_SETTING)
    if chosen and chosen.isdigit() and await db.scalar(select(Customer.id).where(Customer.id == int(chosen))):
        return int(chosen)
    names = [name.casefold() for name in _CUSTOMER_NAMES.values()]
    found = await db.scalar(select(Customer.id).where(func.lower(Customer.name).in_(names)).order_by(Customer.id))
    if found is None:
        customer = Customer(name=_CUSTOMER_NAMES.get(lang, _CUSTOMER_NAMES["en"]), kind="company")
        db.add(customer)
        await db.flush()
        found = customer.id
    await set_setting(db, _CUSTOMER_SETTING, str(found))
    return found


async def requests_of(db: AsyncSession, project_ids: Iterable[int]) -> dict[int, int]:
    """Which of these orders are DrukArmy's: order → the request's number."""
    ids = sorted(set(project_ids))
    if not ids:
        return {}
    rows = await db.execute(
        select(DrukArmyTake.project_id, DrukArmyTake.request_id).where(DrukArmyTake.project_id.in_(ids))
    )
    return dict(rows.tuples().all())


# --- An order of theirs --------------------------------------------------------------------


async def block(
    db: AsyncSession, project_id: int, reader: User, sees: Callable[[LibraryFile], bool]
) -> DrukArmyOrder | None:
    """What the order's page says of the request, from what is kept; None – an ordinary order. ``sees`` –
    whether the reader may open a library file."""
    row = await _of_order(db, project_id)
    if row is None:
        return None
    units = dict(row.files or ())
    made = await _files_of(db, units)
    copies = await drukarmy_files.copies(db, row.user_id, list(units))
    variant = await db.get(DrukArmyVariant, row.da_variant_id) if row.da_variant_id else None
    # A deleted person's copies went with them; the library's files did not.
    none = ("failed", "deleted", None) if row.user_id is not None else ("unknown", None, None)
    files = []
    for file in made:
        state, error, here = copies.get(file.id, none)
        files.append(
            DrukArmyOrderFile(
                name=file.library_name,
                qty=units[file.id],
                state=state,
                error=error,
                library_file_id=here.id if here is not None and sees(here) else None,
                params=PartPrintParams.read(file.params),
            )
        )
    mine = row.user_id == reader.id
    return DrukArmyOrder(
        request_id=row.request_id,
        url=_REQUEST_PAGE.format(row.request_id),
        options=[DrukArmyOption.model_validate(option) for option in (variant.options if variant else None) or ()],
        taken_by=await db.scalar(select(User.username).where(User.id == row.user_id)),
        mine=mine,
        take=DrukArmyOrderTake(
            take_id=row.da_id,
            state=row.da_state,
            reserved=row.reserved,
            printed=row.printed,
            shipped=row.shipped,
            read_at=row.read_at,
            line_id=row.line_id,
            wanted=max(0, row.reserved + row.correction),
            rated=bool(row.rated),
            can_refuse=mine and row.da_state not in _OVER,
        ),
        files=files,
        notes=row.notes or [],
        can_retry=mine and any(file.state in ("failed", "withheld") for file in files),
    )


async def load_files(db: AsyncSession, actor: FolderActor, project_id: int, *, authority: Any) -> None:
    """Ask for what is missing of an order's files again, with fresh links."""
    take_id = await _own_take(db, actor.user, project_id)
    await drukarmy_folders.check(db, actor)
    _, (facts, listed, _) = await ask(db, actor.user, lambda token: _read(token, take_id))
    async with _making():
        await db.commit()
        row = await _of_order(db, project_id)
        files = await _files_of(db, [file_id for file_id, _ in row.files or ()]) if row is not None else []
        if not files:
            return
        da_product = await db.get(DrukArmyProduct, files[0].da_product_id, populate_existing=True)
        variant = await db.get(DrukArmyVariant, row.da_variant_id) if row.da_variant_id else None
        folders = await _folders(db, actor, da_product, variant, facts)
        job, said = await drukarmy_files.plan(db, actor, authority, _said_now(files, listed or ()), folders, variant)
        notes = row.notes or []
        row.notes = [*notes, *(note for note in said if note not in notes)]
        await db.commit()
        file_runtime.submit(job)


async def _of_order(db: AsyncSession, project_id: int) -> DrukArmyTake | None:
    return await db.scalar(
        select(DrukArmyTake).where(DrukArmyTake.project_id == project_id).execution_options(populate_existing=True)
    )


async def _files_of(db: AsyncSession, ids: Iterable[int]) -> list[DrukArmyProductFile]:
    """In the order asked for."""
    wanted = list(ids)
    rows = await db.scalars(
        select(DrukArmyProductFile).where(DrukArmyProductFile.id.in_(wanted)).execution_options(populate_existing=True)
    )
    return sorted(rows, key=lambda row: wanted.index(row.id))


def _said_now(
    rows: Sequence[DrukArmyProductFile], listed: Sequence[SpecFile]
) -> list[tuple[DrukArmyProductFile, SpecFile | None]]:
    """Each file with what DrukArmy says of it now. One renamed there is the only one left of its moment."""
    named = {(file.created_at, file.da_name): file for file in listed}
    ours = {(row.da_created_at, row.da_name) for row in rows}
    renamed: dict[datetime, list[SpecFile]] = defaultdict(list)
    for key, file in named.items():
        if key not in ours:
            renamed[file.created_at].append(file)
    lost = [row.da_created_at for row in rows if (row.da_created_at, row.da_name) not in named]

    def now(row: DrukArmyProductFile) -> SpecFile | None:
        same = named.get((row.da_created_at, row.da_name))
        others = renamed[row.da_created_at]
        return same or (others[0] if len(others) == 1 == lost.count(row.da_created_at) else None)

    return [(row, now(row)) for row in rows]


# --- What is deleted here ------------------------------------------------------------


async def detach_project(db: AsyncSession, project_id: int) -> None:
    """An order about to go leaves its take: at DrukArmy it is still taken."""
    await db.execute(
        update(DrukArmyTake).where(DrukArmyTake.project_id == project_id).values(project_id=None, line_id=None)
    )


async def detach_line(db: AsyncSession, line_id: int) -> None:
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.line_id == line_id).values(line_id=None))


async def detach_customer(db: AsyncSession, customer_id: int) -> None:
    """A customer about to go; the next one may get its number."""
    await db.execute(delete(Settings).where(Settings.key == _CUSTOMER_SETTING, Settings.value == str(customer_id)))
