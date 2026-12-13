"""Quick actions on a downtime record from its alert («Extended maintenance», spec §6.8).

The alert of a failure that opened a record or joined one carries one row (``alert_row``):
**Cause** — a category, then a cause of the catalogue (``dt:c`` → ``dt:cc`` → ``dt:cs``);
**Description** — the next text message replaces it (``dt:n``, an FSM state); **Close
downtime** — now (``dt:x``). Every tap and the reply ask everything again in the session that
writes: the journal is on, the chat's group has ``maintenance:update``, the record still exists
and its printer is inside the chat's scope (a record of a deleted printer only for a chat
without one, as on the web). A refused tap answers an alert and writes nothing. The writes go
through ``services/downtime_records``; parts, acts and stock are not done in Telegram.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, get_args

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from backend.app.core import database
from backend.app.i18n import escape_md, get_language, t
from backend.app.models.downtime import DowntimeCause, DowntimeRecord
from backend.app.models.printer import Printer
from backend.app.schemas.downtime import CauseCategory
from backend.app.services import downtime_causes, downtime_records
from backend.app.services.maintenance_reset import Performer
from backend.app.services.telegram_handlers.common import NS, has_perm

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.app.models.telegram_chat import TelegramChat

router = Router()
logger = logging.getLogger(__name__)

#: The notifications whose alert carries the row (each trigger opens or joins the record first).
ALERT_EVENTS = frozenset({"printer_error", "print_failed", "ai_failure_detection", "printer_offline"})
CATEGORIES: tuple[str, ...] = get_args(CauseCategory)
RIGHT = "maintenance:update"
#: ``DowntimeRecordCreate.description``'s bound on the web.
MAX_DESCRIPTION = 4000


class DowntimeNoteState(StatesGroup):
    waiting_for_note = State()


def alert_row(lang: str, record_id: int) -> list[InlineKeyboardButton]:
    """The alert's row for an open record."""
    return [
        InlineKeyboardButton(text=f"\U0001f3f7 {t(lang, NS, 'downtime.btn_cause')}", callback_data=f"dt:c:{record_id}"),
        InlineKeyboardButton(text=f"✏️ {t(lang, NS, 'downtime.btn_note')}", callback_data=f"dt:n:{record_id}"),
        InlineKeyboardButton(text=f"✅ {t(lang, NS, 'downtime.btn_close')}", callback_data=f"dt:x:{record_id}"),
    ]


async def alert_record_id(db: AsyncSession, tg_chat: TelegramChat, event_type: str, printer_id: int) -> int | None:
    """The record an alert's row is for — None when the alert gets no row."""
    if event_type not in ALERT_EVENTS or not tg_chat.has_permission(RIGHT):
        return None
    if not await downtime_records.is_enabled(db):
        return None
    return await downtime_records.open_record_id(db, printer_id)


# -- the checks every tap repeats ----------------------------------------------------


def _in_scope(tg_chat: TelegramChat | None, printer_id: int | None) -> bool:
    if tg_chat is None:
        return True
    if printer_id is None:
        # A deleted printer's record: only a chat that sees every printer (the web's rule).
        return tg_chat.printer_scope() is None
    return tg_chat.allows_printer(printer_id)


async def _refusal(db: AsyncSession, tg_chat: TelegramChat | None, record: DowntimeRecord | None) -> str | None:
    """The key of the refusal, or None when the chat may act on the record."""
    if not has_perm(tg_chat, RIGHT):
        return "auth.no_permission"
    if not await downtime_records.is_enabled(db):
        return "downtime.off"
    if record is None:
        return "downtime.gone"
    if not _in_scope(tg_chat, record.printer_id):
        return "auth.not_in_scope"
    return None


async def _record_for_tap(
    db: AsyncSession, callback: CallbackQuery, tg_chat: TelegramChat | None, record_id: int, lang: str
) -> DowntimeRecord | None:
    """The record, or None after answering the refusal."""
    record = await db.get(DowntimeRecord, record_id)
    refusal = await _refusal(db, tg_chat, record)
    if refusal is not None:
        await _alert(callback, t(lang, NS, refusal))
        return None
    return record


async def _alert(callback: CallbackQuery, text: str) -> None:
    try:
        await callback.answer(text, show_alert=True)
    except Exception:  # noqa: BLE001 — refusing must never crash the handler
        logger.debug("Telegram refused the alert answer", exc_info=True)


async def _performer(db: AsyncSession, tg_chat: TelegramChat | None) -> Performer:
    """The chat, with the name of the user it is bound to as it is now (as the maintenance reset)."""
    from backend.app.models.user import User

    user_name = (
        await db.scalar(select(User.username).where(User.id == tg_chat.user_id))
        if tg_chat is not None and tg_chat.user_id
        else None
    )
    return Performer.of_chat(tg_chat, user_name)


def _ids(data: str, count: int) -> list[str]:
    return data.split(":")[2 : 2 + count]


async def _record_printer(db: AsyncSession, record: DowntimeRecord) -> Printer | None:
    return await db.get(Printer, record.printer_id) if record.printer_id is not None else None


async def _usable_causes(db: AsyncSession, record: DowntimeRecord) -> list[DowntimeCause]:
    """The causes the record may be given, as the web offers them: not archived, offered for its printer."""
    printer = await _record_printer(db, record)
    causes = (
        await db.execute(
            select(DowntimeCause)
            .where(DowntimeCause.is_archived.is_(False))
            .order_by(DowntimeCause.sort_order, DowntimeCause.id)
        )
    ).scalars()
    return [cause for cause in causes if cause.id == record.cause_id or downtime_causes.fits(cause, printer)]


def _heading(record: DowntimeRecord, lang: str, key: str) -> str:
    name = record.printer_name or ""
    return f"\U0001f3f7 *{escape_md(name)}*\n{escape_md(t(lang, NS, key))}" if name else escape_md(t(lang, NS, key))


def _categories_markup(lang: str, record_id: int, causes: list[DowntimeCause]) -> InlineKeyboardMarkup:
    present = {cause.category for cause in causes}
    rows = [
        [
            InlineKeyboardButton(
                text=t(lang, NS, f"downtime.category.{category}"), callback_data=f"dt:cc:{record_id}:{category}"
            )
        ]
        for category in CATEGORIES
        if category in present
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


# -- Cause ----------------------------------------------------------------------------


@router.callback_query(F.data.startswith("dt:c:"))
async def cb_cause(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """The categories that have a cause to pick, in a message of their own under the alert."""
    lang = await get_language()
    (record_id,) = _ids(callback.data, 1)
    async with database.async_session() as db:
        record = await _record_for_tap(db, callback, tg_chat, int(record_id), lang)
        if record is None:
            return
        causes = await _usable_causes(db, record)
    await callback.answer()
    if not causes:
        await callback.message.answer(escape_md(t(lang, NS, "downtime.no_causes")))
        return
    await callback.message.answer(
        _heading(record, lang, "downtime.pick_category"),
        reply_markup=_categories_markup(lang, record.id, causes),
    )


@router.callback_query(F.data.startswith("dt:cb:"))
async def cb_cause_back(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """Back from a category's causes to the categories."""
    lang = await get_language()
    (record_id,) = _ids(callback.data, 1)
    async with database.async_session() as db:
        record = await _record_for_tap(db, callback, tg_chat, int(record_id), lang)
        if record is None:
            return
        causes = await _usable_causes(db, record)
    await callback.answer()
    await callback.message.edit_text(
        _heading(record, lang, "downtime.pick_category"),
        reply_markup=_categories_markup(lang, record.id, causes),
    )


@router.callback_query(F.data.startswith("dt:cc:"))
async def cb_cause_category(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """A category's causes."""
    lang = await get_language()
    record_id, category = _ids(callback.data, 2)
    async with database.async_session() as db:
        record = await _record_for_tap(db, callback, tg_chat, int(record_id), lang)
        if record is None:
            return
        causes = [cause for cause in await _usable_causes(db, record) if cause.category == category]
    await callback.answer()
    rows = [
        [
            InlineKeyboardButton(
                text=downtime_records.cause_label(cause, lang), callback_data=f"dt:cs:{record.id}:{cause.id}"
            )
        ]
        for cause in causes
    ]
    rows.append(
        [InlineKeyboardButton(text=f"◀️ {t(lang, NS, 'downtime.btn_back')}", callback_data=f"dt:cb:{record.id}")]
    )
    await callback.message.edit_text(
        _heading(record, lang, "downtime.pick_cause"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("dt:cs:"))
async def cb_cause_set(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """The cause picked: written against the chat; an archived cause only if it is the record's already."""
    lang = await get_language()
    record_id, cause_id = _ids(callback.data, 2)
    async with database.async_session() as db:
        record = await _record_for_tap(db, callback, tg_chat, int(record_id), lang)
        if record is None:
            return
        cause = await db.get(DowntimeCause, int(cause_id))
        if cause is None or (
            cause.id != record.cause_id
            and (cause.is_archived or not downtime_causes.fits(cause, await _record_printer(db, record)))
        ):
            await _alert(callback, t(lang, NS, "downtime.cause_gone"))
            return
        await downtime_records.edit(db, record, performer=await _performer(db, tg_chat), cause_id=cause.id)
        label = downtime_records.cause_label(cause, lang)
        await db.commit()
    await callback.answer(f"\U0001f3f7 {t(lang, NS, 'downtime.cause_set', name=label)}")
    try:
        await callback.message.edit_text(escape_md(f"\U0001f3f7 {t(lang, NS, 'downtime.cause_set', name=label)}"))
    except Exception:  # noqa: BLE001 — the cause is written; the picker staying is cosmetic
        logger.debug("Could not replace the cause picker", exc_info=True)


# -- Description ----------------------------------------------------------------------


@router.callback_query(F.data.startswith("dt:n:"))
async def cb_note(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    """Ask for the description; the next text message replaces the record's."""
    lang = await get_language()
    (record_id,) = _ids(callback.data, 1)
    async with database.async_session() as db:
        record = await _record_for_tap(db, callback, tg_chat, int(record_id), lang)
        if record is None:
            return
    await callback.answer()
    text = _heading(record, lang, "downtime.note_prompt")
    if record.description:
        text += "\n\n" + escape_md(t(lang, NS, "downtime.note_current", text=record.description))
    await callback.message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"❌ {t(lang, NS, 'downtime.btn_cancel')}", callback_data=f"dt:nx:{record.id}"
                    )
                ]
            ]
        ),
    )
    await state.set_state(DowntimeNoteState.waiting_for_note)
    await state.update_data(downtime_record_id=record.id)


@router.callback_query(F.data.startswith("dt:nx:"))
async def cb_note_cancel(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    lang = await get_language()
    await state.clear()
    await callback.answer()
    await callback.message.edit_text(escape_md(t(lang, NS, "downtime.note_cancelled")))


@router.message(DowntimeNoteState.waiting_for_note)
async def msg_note(message: Message, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    lang = await get_language()
    record_id = (await state.get_data()).get("downtime_record_id")
    if not record_id:
        await state.clear()
        return
    text = (message.text or "").strip()
    if not text:
        await message.answer(escape_md(t(lang, NS, "downtime.note_text_only")))
        return
    async with database.async_session() as db:
        record = await db.get(DowntimeRecord, int(record_id))
        refusal = await _refusal(db, tg_chat, record)
        if refusal is not None:
            await state.clear()
            await message.answer(escape_md(t(lang, NS, refusal)))
            return
        await downtime_records.edit(
            db, record, performer=await _performer(db, tg_chat), description=text[:MAX_DESCRIPTION]
        )
        await db.commit()
    await state.clear()
    await message.answer(escape_md(f"✏️ {t(lang, NS, 'downtime.note_saved')}"))


# -- Close ----------------------------------------------------------------------------


@router.callback_query(F.data.startswith("dt:x:"))
async def cb_close(callback: CallbackQuery, tg_chat: TelegramChat | None = None) -> None:
    """Close the record now; a closed one stays as it is."""
    lang = await get_language()
    (record_id,) = _ids(callback.data, 1)
    async with database.async_session() as db:
        record = await _record_for_tap(db, callback, tg_chat, int(record_id), lang)
        if record is None:
            return
        if record.ended_at is not None:
            await _alert(callback, t(lang, NS, "downtime.already_closed"))
            return
        await downtime_records.close_by_person(db, record, at=None, performer=await _performer(db, tg_chat))
        await db.commit()
    await callback.answer(f"✅ {t(lang, NS, 'downtime.closed')}")
