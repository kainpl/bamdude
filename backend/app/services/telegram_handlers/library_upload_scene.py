"""Send the bot a file: it lands in the library, and prints from there.

The request was "кинув боту 3mf, обрав принтер, надрукував". Everything after
"кинув" already existed — :mod:`library_scene` browses, picks a printer, prints
or queues. The bot simply accepted no documents at all.

So this module owns exactly the missing link: receive, ask where to put it,
store it, and hand off. The hand-off is the existing ``lib:file:{id}``
callback, so the printer picker and dispatch are reused rather than repeated.

⚠️ **The folder is asked BEFORE the download.** Telegram keeps ``file_id``
valid, so nothing is lost by waiting — and an abandoned dialog then costs no
transfer at all instead of twenty megabytes fetched for nothing.

Folders follow the library's folder rule (N56, ``services/library_folder_access``):
the chat files as its linked user and sees every folder when its group reads the
whole library; a chat without a user writes only into shared folders and the root.
The picker offers only folders the chat may write to, and the chosen one is asked
again — the button's data comes back from the client.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from backend.app.i18n import escape_md, get_language, t
from backend.app.services.telegram_handlers.common import NS, has_perm, scene_expired

if TYPE_CHECKING:
    from backend.app.models.telegram_chat import TelegramChat

router = Router()

# Telegram's Bot API lets a bot download at most 20 MB. A local Bot API server
# would raise it; BamDude configures none, so this is the real ceiling.
# ``document.file_size`` arrives with the message, which is what lets us refuse
# by name and number instead of failing minutes into a transfer.
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024

# Where uploads land unless the operator picks otherwise: a shared folder in the
# library root, created on first use.
DEFAULT_FOLDER_NAME = "Telegram"

FOLDER_PAGE = 6


class LibraryUploadState(StatesGroup):
    choosing_folder = State()


async def _chat_actor(db, tg_chat: TelegramChat | None):
    """Who the chat files as (N56 §4): its linked user, if any; it sees every folder
    when its group holds ``library:read_all`` (no chat: auth disabled — everything)."""
    from backend.app.models.user import User
    from backend.app.services.library_folder_access import FolderActor

    user = None
    user_id = getattr(tg_chat, "user_id", None)
    if user_id is not None:
        user = await db.get(User, user_id)
    return FolderActor(user, has_perm(tg_chat, "library:read_all"))


async def _default_folder_id(tg_chat: TelegramChat | None) -> int:
    """The shared ``Telegram`` folder in the root, created the first time a file arrives."""
    from backend.app.core.database import async_session
    from backend.app.services.library_folder_access import writable_folder_named

    async with async_session() as db:
        folder, _made = await writable_folder_named(
            db, DEFAULT_FOLDER_NAME, None, await _chat_actor(db, tg_chat), system=True
        )
        await db.commit()
        return folder.id


async def _folder_choices(default_id: int, tg_chat: TelegramChat | None) -> list[tuple[int | None, str]]:
    """``(id, name)`` for the picker — the default first, then the folders the chat may write to."""
    from backend.app.core.database import async_session
    from backend.app.services.library_folder_access import can_write_folder, load_folder_index

    async with async_session() as db:
        actor = await _chat_actor(db, tg_chat)
        index = await load_folder_index(db, with_files=False)
    writable = sorted(
        (folder.name, fid)
        for fid, folder in index.folders.items()
        if fid != default_id and can_write_folder(folder, actor)
    )
    others = [(fid, name) for name, fid in writable][: FOLDER_PAGE - 1]
    return [(default_id, DEFAULT_FOLDER_NAME), *others]


@router.message(F.document)
async def on_document(message: Message, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    """A file arrived. Check what we can before spending a download on it."""
    lang = await get_language()
    doc = message.document

    # Receiving a file is a write to the library. Gated like every other bot
    # action — by the chat's permissions, not by who happened to send it.
    if not has_perm(tg_chat, "library:upload"):
        await message.answer(escape_md(t(lang, NS, "auth.no_permission")))
        return

    if (doc.file_size or 0) > MAX_DOWNLOAD_BYTES:
        await message.answer(
            escape_md(
                t(
                    lang,
                    NS,
                    "library.upload.too_big",
                    name=doc.file_name or "?",
                    size=round((doc.file_size or 0) / 1048576, 1),
                    limit=MAX_DOWNLOAD_BYTES // 1048576,
                )
            )
        )
        return

    default_id = await _default_folder_id(tg_chat)
    await state.set_state(LibraryUploadState.choosing_folder)
    await state.update_data(file_id=doc.file_id, file_name=doc.file_name or "upload.bin")

    buttons = [
        [InlineKeyboardButton(text=f"\U0001f4c1 {name}", callback_data=f"libup:folder:{fid}")]
        for fid, name in await _folder_choices(default_id, tg_chat)
    ]
    buttons.append([InlineKeyboardButton(text=f"❌ {t(lang, NS, 'library.btn_cancel')}", callback_data="libup:cancel")])

    await message.answer(
        f"\U0001f4e5 *{escape_md(doc.file_name or '?')}*\n\n{escape_md(t(lang, NS, 'library.upload.choose_folder'))}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data == "libup:cancel", LibraryUploadState.choosing_folder)
async def cb_cancel(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    lang = await get_language()
    await state.clear()
    await callback.answer()
    await callback.message.edit_text(escape_md(t(lang, NS, "library.upload.cancelled")))


def _chat_authority(tg_chat, authority_type):
    """The chat as the actor of a new file's picture — its row id with its (provider, chat) pair. Never "all
    allowed" for a missing chat, and never a reason the file itself is not saved: an incomplete identity is no
    descriptor (authority_missing for a STEP picture), not an error."""
    identity = tuple(getattr(tg_chat, name, None) for name in ("id", "provider_id", "chat_id"))
    if tg_chat is None or not all(isinstance(value, int) for value in identity):
        return None
    return authority_type.telegram_chat(*identity)


@router.callback_query(F.data.startswith("libup:folder:"), LibraryUploadState.choosing_folder)
async def cb_folder_chosen(callback: CallbackQuery, state: FSMContext, tg_chat: TelegramChat | None = None) -> None:
    """Folder picked — now fetch the bytes and store them."""

    from backend.app.core.database import async_session
    from backend.app.models.library import LibraryFolder

    lang = await get_language()
    data = await state.get_data()
    file_id, file_name = data.get("file_id"), data.get("file_name")
    if not file_id:
        # The wizard died with a restart; say so rather than "failed", which
        # reads as a refusal. Same helper the other scenes use.
        await scene_expired(callback, lang)
        await state.clear()
        return

    folder_id = int(callback.data.split(":")[2])
    await callback.answer()

    # The button's data comes from the client: the chosen folder is asked again (N56).
    from backend.app.services.library_folder_access import can_write_folder

    async with async_session() as db:
        chosen = await db.get(LibraryFolder, folder_id)
        refused = chosen is not None and not can_write_folder(chosen, await _chat_actor(db, tg_chat))
    if refused:
        await callback.message.edit_text(escape_md(t(lang, NS, "library.upload.folder_refused")))
        await state.clear()
        return

    await callback.message.edit_text(escape_md(t(lang, NS, "library.upload.saving", name=file_name)))

    from backend.app.services.model_import import new_staging_file, staging

    # Downloaded straight into a staging file: the library takes it from disk, never whole from memory.
    async with staging(await asyncio.to_thread(new_staging_file)) as staged:
        try:
            await callback.bot.download(file_id, destination=staged)
        except Exception as e:  # noqa: BLE001 — any transport failure reads the same to the operator
            await callback.message.edit_text(escape_md(t(lang, NS, "library.upload.download_failed", error=str(e))))
            await state.clear()
            return
        await _store_downloaded(callback, state, lang, tg_chat, folder_id, file_name, staged)


async def _store_downloaded(callback, state, lang, tg_chat, folder_id, file_name, staged) -> None:
    """The downloaded file into the library, through the one ingest door."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from backend.app.api.routes.library import store_library_upload
    from backend.app.core.database import async_session
    from backend.app.models.library import LibraryFolder
    from backend.app.services.library_folder_access import can_write_folder
    from backend.app.services.library_preview_jobs import Authority

    async with async_session() as db:
        folder = (await db.execute(select(LibraryFolder).where(LibraryFolder.id == folder_id))).scalar_one_or_none()
        if folder is not None and not can_write_folder(folder, await _chat_actor(db, tg_chat)):
            # Made private while the file downloaded.
            await callback.message.edit_text(escape_md(t(lang, NS, "library.upload.folder_refused")))
            await state.clear()
            return
        try:
            result = await store_library_upload(
                db,
                filename=file_name,
                staged=staged,
                target_folder=folder,
                authority=_chat_authority(tg_chat, Authority),
            )
            # ⚠️ ``result.file`` may be a row this upload did not create — the
            # bytes were already in the library, so that row is what gets used.
            library_file = result.file
            duplicate_of = library_file.id if result.outcome != "created" else None
        except HTTPException as e:
            # ⚠️ Shown verbatim. These messages were written for a human —
            # "the file is not a valid 3MF archive" and the like — and a second
            # vocabulary for the same rejections would only be a worse one.
            await callback.message.edit_text(escape_md(str(e.detail)))
            await state.clear()
            return
        except Exception:
            await callback.message.edit_text(escape_md(t(lang, NS, "library.upload.failed")))
            await state.clear()
            return

        # ⚠️ Printability comes from the TAG, which since 2026-08-16 is decided
        # by what is inside the container rather than by its name. A model
        # called ``something.gcode.3mf`` gets no Print button here, because the
        # printer would answer thirty seconds later that it cannot parse it.
        printable = "gcode" in (library_file.file_tags or [])
        file_pk, stored_name = library_file.id, library_file.filename

    await state.clear()

    lines = [f"✅ *{escape_md(stored_name)}*", escape_md(t(lang, NS, "library.upload.saved"))]
    if duplicate_of:
        lines.append(escape_md(t(lang, NS, "library.upload.duplicate")))

    buttons: list[list[InlineKeyboardButton]] = []
    if printable:
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"\U0001f5a8 {t(lang, NS, 'library.upload.btn_print')}", callback_data=f"lib:file:{file_pk}"
                )
            ]
        )
    else:
        # Said plainly rather than by omission: the operator sent a model on
        # purpose and should learn why no Print button appeared.
        lines.append(escape_md(t(lang, NS, "library.upload.not_sliced")))

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None,
    )
