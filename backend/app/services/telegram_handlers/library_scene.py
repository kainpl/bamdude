"""Print from Library scene - select file → select printer → confirm → start."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from backend.app.i18n import escape_md, get_language, t
from backend.app.services.telegram_handlers.common import (
    NS,
    deny_out_of_scope,
    get_printers_data,
    has_perm,
    next_queue_position,
    refusal_text,
    resolve_queue_id,
    saved_queue_options,
    scene_expired,
)
from backend.app.services.telegram_handlers.pagination import build_page_nav
from backend.app.utils.model_compatibility import model_compatibility

if TYPE_CHECKING:
    from backend.app.models.telegram_chat import TelegramChat

router = Router()

PAGE_SIZE = 8


class LibraryPrintState(StatesGroup):
    selecting_file = State()
    selecting_printer = State()
    confirming = State()


async def _get_library_files(offset: int = 0, limit: int = PAGE_SIZE):
    """Get printable library files.

    ⚠️ This asked for ``file_type == "3mf"`` until 2026-08-16, which is the
    exact opposite of printable: ``detect_file_type`` collapses ``.gcode.3mf``
    to ``"gcode"`` and leaves ``"3mf"`` for unsliced project packages. Measured
    against a live farm, the list offered 29 files that cannot be printed and
    hid the 103 that can. ``is_printable`` is the shared predicate — the SQL
    twin of the ``gcode`` tag the web UI gates on.

    Trashed files are excluded too; they were not before, so a file deleted in
    the web UI stayed printable from the bot.
    """
    from sqlalchemy import func, select

    from backend.app.core.database import async_session
    from backend.app.models.library import LibraryFile

    printable = (LibraryFile.deleted_at.is_(None), LibraryFile.is_printable())

    async with async_session() as db:
        total = (await db.execute(select(func.count(LibraryFile.id)).where(*printable))).scalar() or 0

        result = await db.execute(
            select(LibraryFile).where(*printable).order_by(LibraryFile.created_at.desc()).offset(offset).limit(limit)
        )
        files = list(result.scalars().all())

    return files, total


@router.callback_query(F.data == "lib:start")
async def cb_library_start(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    """Entry point for Print from Library."""
    lang = await get_language()

    if not (has_perm(tg_chat, "library:read") and has_perm(tg_chat, "printers:control")):
        await callback.answer(t(lang, NS, "auth.no_permission"), show_alert=True)
        return

    await callback.answer()
    await state.set_state(LibraryPrintState.selecting_file)
    await state.update_data(offset=0)
    await _show_file_list(callback, lang, 0)


async def _show_file_list(callback: CallbackQuery, lang: str, offset: int) -> None:
    files, total = await _get_library_files(offset)

    if not files and offset == 0:
        await callback.message.edit_text(
            f"\U0001f4c2 *{escape_md(t(lang, NS, 'library.title'))}*\n\n{escape_md(t(lang, NS, 'library.no_files'))}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=f"\u25c0\ufe0f {t(lang, NS, 'printers.btn_main_menu')}", callback_data="menu:main"
                        )
                    ],
                ]
            ),
        )
        return

    lines = [
        f"\U0001f4c2 *{escape_md(t(lang, NS, 'library.title'))}*",
        escape_md(t(lang, NS, "library.select_file")),
    ]

    btns = []
    for f in files:
        btns.append(
            [
                InlineKeyboardButton(
                    text=f"\U0001f4c4 {f.filename}",
                    callback_data=f"lib:file:{f.id}",
                )
            ]
        )

    nav = build_page_nav(total, offset, PAGE_SIZE, "page:lib:", lang)
    if nav:
        btns.append(nav)

    btns.append(
        [
            InlineKeyboardButton(
                text=f"\u274c {t(lang, NS, 'library.btn_cancel')}",
                callback_data="lib:cancel",
            )
        ]
    )

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=btns),
    )


@router.callback_query(F.data.startswith("page:lib:"))
async def cb_library_page(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    lang = await get_language()
    offset = int(callback.data.split(":")[2])
    await callback.answer()
    await state.update_data(offset=offset)
    await _show_file_list(callback, lang, offset)


@router.callback_query(F.data.startswith("lib:file:"))
async def cb_library_select_file(
    callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None
) -> None:
    """File selected - show printer list."""
    lang = await get_language()
    file_id = int(callback.data.split(":")[2])
    await callback.answer()

    # Get file info
    from sqlalchemy import select

    from backend.app.core.database import async_session
    from backend.app.models.library import LibraryFile

    async with async_session() as db:
        result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
        lib_file = result.scalar_one_or_none()

    if not lib_file:
        await callback.message.edit_text(escape_md("File not found"))
        await state.clear()
        return

    # Get sliced_for_model from metadata for printer filtering
    sliced_for_model = None
    if lib_file.file_metadata and isinstance(lib_file.file_metadata, dict):
        sliced_for_model = lib_file.file_metadata.get("sliced_for_model")

    await state.set_state(LibraryPrintState.selecting_printer)
    await state.update_data(file_id=file_id, file_name=lib_file.filename, sliced_for_model=sliced_for_model)

    # Show idle printers, filtered by model if available
    printers = await get_printers_data(tg_chat)
    idle_printers = [p for p in printers if p["connected"] and p["state"] in ("IDLE", "FINISH")]
    if sliced_for_model:
        idle_printers = [
            p
            for p in idle_printers
            if model_compatibility(sliced_for_model, p.get("effective_model") or p["model"]) in ("exact", "compatible")
        ]
        idle_printers.sort(
            key=lambda p: model_compatibility(sliced_for_model, p.get("effective_model") or p["model"]) != "exact"
        )

    if not idle_printers:
        await callback.message.edit_text(
            f"\U0001f5a8 {escape_md(t(lang, NS, 'library.no_compatible_printers' if sliced_for_model else 'library.no_printers'))}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=f"\u25c0\ufe0f {t(lang, NS, 'printers.btn_back')}", callback_data="lib:start"
                        )
                    ],
                ]
            ),
        )
        return

    lines = [
        f"\U0001f4c4 *{escape_md(lib_file.filename)}*\n",
        escape_md(t(lang, NS, "library.select_printer")),
    ]

    btns = []
    for p in idle_printers:
        btns.append(
            [
                InlineKeyboardButton(
                    text=f"\U0001f5a8 {p['name']}{' ≈' if sliced_for_model and model_compatibility(sliced_for_model, p.get('effective_model') or p['model']) == 'compatible' else ''}",
                    callback_data=f"lib:printer:{p['id']}",
                )
            ]
        )

    btns.append(
        [
            InlineKeyboardButton(
                text=f"\u25c0\ufe0f {t(lang, NS, 'printers.btn_back')}",
                callback_data="lib:start",
            )
        ]
    )

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=btns),
    )


@router.callback_query(F.data.startswith("lib:printer:"))
async def cb_library_select_printer(
    callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None
) -> None:
    """Printer selected - show confirmation."""
    lang = await get_language()
    printer_id = int(callback.data.split(":")[2])
    if await deny_out_of_scope(callback, tg_chat, printer_id):
        return
    await callback.answer()

    data = await state.get_data()
    file_name = data.get("file_name", "?")

    printers = await get_printers_data(tg_chat)
    printer = next((p for p in printers if p["id"] == printer_id), None)
    printer_name = printer["name"] if printer else f"#{printer_id}"

    await state.set_state(LibraryPrintState.confirming)
    await state.update_data(
        printer_id=printer_id,
        printer_name=printer_name,
        printer_model=(printer.get("effective_model") or printer["model"]) if printer else None,
    )

    text = (
        f"\u2705 *{escape_md(t(lang, NS, 'library.confirm_title'))}*\n\n"
        f"\U0001f4c4 {escape_md(t(lang, NS, 'library.confirm_file'))}: *{escape_md(file_name)}*\n"
        f"\U0001f5a8 {escape_md(t(lang, NS, 'library.confirm_printer'))}: *{escape_md(printer_name)}*"
    )
    if model_compatibility(data.get("sliced_for_model"), data.get("printer_model")) == "compatible":
        text += "\n\n" + escape_md(
            t(
                lang,
                NS,
                "model_compatible_warning",
                file_model=data["sliced_for_model"],
                printer_model=data["printer_model"],
            )
        )

    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"\u25b6\ufe0f {t(lang, NS, 'library.btn_print_now')}", callback_data="lib:print_now"
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=f"\U0001f4cb {t(lang, NS, 'library.btn_add_queue')}", callback_data="lib:add_queue"
                    )
                ],
                [InlineKeyboardButton(text=f"\u274c {t(lang, NS, 'library.btn_cancel')}", callback_data="lib:cancel")],
            ]
        ),
    )


@router.callback_query(F.data == "lib:print_now")
async def cb_library_print_now(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    """Print now - dispatch via background_dispatch (FTP upload + start)."""
    lang = await get_language()

    data = await state.get_data()
    file_id = data.get("file_id")
    file_name = data.get("file_name")
    printer_id = data.get("printer_id")
    printer_name = data.get("printer_name")

    await state.clear()

    # ⚠️ Missing state here is not a refusal — it is a wizard that stopped
    # existing while its buttons stayed on screen (a backend restart). Saying
    # "failed" claimed the print was rejected.
    if not file_id or not printer_id:
        await scene_expired(callback, lang)
        return

    try:
        from backend.app.core.database import async_session
        from backend.app.models.printer import Printer
        from backend.app.services.background_dispatch import background_dispatch
        from backend.app.services.domain_authority import capture_chat_writer, fresh
        from backend.app.services.print_option_defaults import preference_options

        async with async_session() as db:
            authority = await capture_chat_writer(db, tg_chat)
            principal = await fresh(
                db, authority, permissions=("printers:control", "library:read"), printer_id=printer_id
            )
            owner_id = principal.user.id if principal is not None else None
            owner_name = principal.user.username if principal is not None else None
            printer = await db.get(Printer, printer_id)
            profile = (
                await preference_options(db, principal.user if principal is not None else None, printer.model)
                if printer is not None
                else None
            )

        await background_dispatch.dispatch_print_library_file(
            file_id=file_id,
            filename=file_name,
            printer_id=printer_id,
            printer_name=printer_name or f"#{printer_id}",
            options=profile.for_printer_queue() if profile is not None else {},
            requested_by_user_id=owner_id,
            requested_by_username=owner_name,
            authority=authority,
        )

        await callback.answer(f"\u2705 {t(lang, NS, 'library.print_dispatched')}")
    except Exception as exc:
        # The claim's refusals (a filament the chat may not print with, N52 N1) are the queue's
        # own ``{"code", "params", "message"}`` -- the operator reads which one it was.
        await callback.answer(refusal_text(exc, lang, "library.failed"), show_alert=True)

    from backend.app.services.telegram_handlers.start import cmd_start

    await cmd_start(callback.message)


@router.callback_query(F.data == "lib:add_queue")
async def cb_library_add_queue(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    """Add to queue instead of printing now."""
    lang = await get_language()

    data = await state.get_data()
    file_id = data.get("file_id")
    printer_id = data.get("printer_id")

    await state.clear()

    # ⚠️ Missing state here is not a refusal — it is a wizard that stopped
    # existing while its buttons stayed on screen (a backend restart). Saying
    # "failed" claimed the print was rejected.
    if not file_id or not printer_id:
        await scene_expired(callback, lang)
        return

    from backend.app.core.database import async_session
    from backend.app.models.library import LibraryFile
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.services import queue_sources
    from backend.app.services.queue_source_capture import (
        capture_staged,
        discard_staged,
        plan_capture,
        publish_staged,
        staged_requirements,
    )

    queue_id = await resolve_queue_id(printer_id)
    if queue_id is None:
        await callback.answer(t(lang, NS, "library.failed"), show_alert=True)
        return
    # The header this insert is validated against (G03 B, A25), compared under the lane before the row is added.
    from backend.app.services.printer_occupancy import queue_header_identity

    queue_identity = await queue_header_identity(queue_id)

    staged = None
    try:
        # \u26a0\ufe0f The file is copied into ``queue-sources`` BEFORE the row exists (spec
        # \u00a75): the operator pressed a button on a phone, and the job has to
        # survive the machine that file came from being shut down. The session is
        # closed for the copy \u2014 it can take minutes over a share \u2014 and the row is
        # written inside the publication's own transaction, with the blob's.
        async with async_session() as db:
            from backend.app.models.printer import Printer
            from backend.app.services.domain_authority import capture_chat_writer

            authority = await capture_chat_writer(db, tg_chat)
            target = await db.get(Printer, printer_id)
            printer_identity = target.connector_identity if target is not None else None
            # \u26a0\ufe0f ``file_id`` is a LIBRARY id and is resolved as one, with no
            # fall-through to any other table: archive ids and library ids are
            # independent sequences, so a stale id very often names a real,
            # unrelated archive \u2014 and capturing THAT would queue a stranger's
            # model under this file's name (see ``queue_batch.py``). It is also
            # the first time this door checks the file exists at all.
            library_file = (
                await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))
            ).scalar_one_or_none()
            # A file that is gone needs no special branch here: ``plan_capture``
            # refuses a source it cannot resolve with the same 422 the queue's
            # other doors answer, the handler below turns that into the sentence
            # the operator reads, and the scene ends the way every other outcome
            # does — back at the menu, rather than returning from the middle.
            plan = plan_capture(library_file=library_file)
        staged = await capture_staged(plan)
        from backend.app.services.filament_requirements import PrintRequirementsCache
        from backend.app.services.queue_add import _check_captured_model

        requirements = await staged_requirements(
            staged, PrintRequirementsCache(), None, library_file, None, allow_raw_gcode=True
        )
        async with async_session() as db:
            await _check_captured_model(db, printer_id, requirements.model if requirements else None)

        async def attach(session, source) -> None:
            from backend.app.services.domain_authority import fresh
            from backend.app.services.queue_ops import queue_scope_lock

            async with queue_scope_lock(session, queue_id):
                from backend.app.services.printer_occupancy import queue_header_holds

                if not await queue_header_holds(session, queue_id, queue_identity):
                    raise LookupError("The printer's queue changed; nothing was added")
                principal = await fresh(
                    session, authority, permissions=("queue:create", "library:read"), printer_id=printer_id
                )
                owner = principal.user if principal is not None else None
                options = await saved_queue_options(session, owner, printer_id, staged.receipt.swap_fact.value)
                # The chat may print every filament the job asks for (N52 §6.3): its group's rule
                # intersected with its linked person's, read under the rechecked authority.
                from backend.app.core.filament_scope import writer_filament_scope
                from backend.app.services.filament_intake import ensure_job_allowed
                from backend.app.services.filament_policy import choices_policy

                ensure_job_allowed(
                    await writer_filament_scope(session, authority), requirements, choices_policy(options)
                )
                session.add(
                    PrintQueueItem(
                        queue_source_id=source.id,
                        source_snapshot=queue_sources.snapshot_for(staged.receipt, source),
                        queue_id=queue_id,
                        library_file_id=file_id,
                        status="pending",
                        position=await next_queue_position(session, queue_id),
                        created_by_id=owner.id if owner is not None else None,
                        **options,
                    )
                )
                await session.flush()
                # The card's counter in the transaction that adds the row, as every web door does (G03 D7.2).
                from backend.app.services.queue_counters import update_queue_counters

                await update_queue_counters(session, queue_id)

        from backend.app.services.domain_authority import chat_source_access

        await publish_staged(
            staged,
            attach,
            authority=authority,
            permissions=("queue:create", "library:read"),
            printer_id=printer_id,
            process_lanes=(queue_id,),
            source_access=chat_source_access(file_id, printer_id, printer_identity, queue_id),
        )
        from backend.app.services.queue_add_effects import announce_queue_add

        await announce_queue_add(staged.receipt.display_filename, printer_id)
        await callback.answer(f"\u2705 {t(lang, NS, 'library.queued')}")
    except Exception as exc:
        # Whatever went wrong, the bytes nobody is going to print are given back
        # (\u00a75 step 7) \u2014 and the operator is told which refusal it was, not just
        # "failed": busy, no space and an unreadable source are different answers
        # and only one of them means "try again in a moment".
        await discard_staged(staged)
        await callback.answer(refusal_text(exc, lang, "library.failed"), show_alert=True)

    # Return to main menu
    from backend.app.services.telegram_handlers.start import cmd_start

    await cmd_start(callback.message)


@router.callback_query(F.data == "lib:cancel")
async def cb_library_cancel(callback: CallbackQuery, state: FSMContext, **kwargs) -> None:
    """Cancel library scene."""
    await state.clear()
    await callback.answer()
    from backend.app.services.telegram_handlers.start import cmd_start

    await cmd_start(callback.message)
