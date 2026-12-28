"""Where DrukArmy's files lie: a person's setting and the folders of the products (spec drukarmy-orders, §2).

The one writer of ``drukarmy_settings`` and ``drukarmy_folders``.

A folder is remembered by its number: a person may rename it or move it, and it is still the one. A
new one has its PARENT's owner and sharing – the library's own by-name helper makes a folder the
caller's or everyone's, and here a colleague's lent folder must stay the colleague's. The root of
the farm's shared folder is looked for among shared ones only, a person's own among theirs, and a
share answers only when a person picked it.

``place`` makes folders and expects its caller to take the takes one by one
(``services/drukarmy_takes``); nothing here commits.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from backend.app.i18n import current_language
from backend.app.models.drukarmy import DrukArmyFolder, DrukArmyProduct, DrukArmySettings, DrukArmyVariant
from backend.app.models.library import LibraryFolder
from backend.app.schemas.drukarmy import DrukArmyFolderSetting, DrukArmyText
from backend.app.services.drukarmy_reading import in_language
from backend.app.services.library_folder_access import (
    FolderActor,
    can_write_folder,
    external_directory,
    get_writable_folder,
    make_external_subfolder,
    owns,
)
from backend.app.services.product_sync import apply_folder_products
from backend.app.utils.filename import safe_path_component

_ROOT_NAMES = {"uk": "ДрукАрмія", "en": "PrintArmy"}
_MAX_NAME_BYTES = 200


def _root_name() -> str:
    return _ROOT_NAMES.get(current_language(), _ROOT_NAMES["en"])


def folder_name(code: str, name: DrukArmyText, lang: str) -> str:
    """ "W12345 Case": the code first, so the folders stand in its order."""
    return _component(f"{code} {in_language(name, lang) or ''}", code)


def _component(name: str, fallback: str) -> str:
    return safe_path_component(name.replace(": ", " – "), fallback=fallback, max_bytes=_MAX_NAME_BYTES)


# --- The setting -------------------------------------------------------------------


async def setting(db: AsyncSession, actor: FolderActor) -> DrukArmyFolderSetting:
    """What the person chose, and the way to the folder; None for one they do not reach any more."""
    row = await db.get(DrukArmySettings, actor.user.id)
    kind = row.folder_kind if row else "own"
    if kind == "picked":
        try:
            folder = await get_writable_folder(db, row.folder_id, actor)
        except HTTPException:
            return DrukArmyFolderSetting(kind=kind, folder_id=row.folder_id, path=None)
    else:
        folder = await _found_root(db, actor, kind)
    return DrukArmyFolderSetting(
        kind=kind,
        folder_id=folder.id if folder else None,
        path=await _way(db, folder) if folder else _root_name(),
    )


async def choose(db: AsyncSession, actor: FolderActor, kind: str, folder_id: int | None) -> None:
    """Where this person's files go from now on; nothing that is there already moves."""
    if kind == "picked":
        folder = await get_writable_folder(db, folder_id, actor)
        await _refuse_unwritable_share(folder)
    else:
        folder = await _found_root(db, actor, kind)
    await _remember_root(db, actor, kind, folder)


async def _remember_root(db: AsyncSession, actor: FolderActor, kind: str, folder: LibraryFolder | None) -> None:
    row = await db.get(DrukArmySettings, actor.user.id)
    if row is None:
        row = DrukArmySettings(user_id=actor.user.id)
        db.add(row)
    row.folder_kind, row.folder_id = kind, folder.id if folder else None
    await db.flush()


async def _way(db: AsyncSession, folder: LibraryFolder) -> str:
    names, seen = [folder.name], {folder.id}
    while folder.parent_id is not None and folder.parent_id not in seen:
        parent = await db.get(LibraryFolder, folder.parent_id)
        if parent is None:
            break
        seen.add(parent.id)
        names.append(parent.name)
        folder = parent
    return " / ".join(reversed(names))


# --- The root -------------------------------------------------------------------------


async def check(db: AsyncSession, actor: FolderActor) -> None:
    """Refuse a folder the files could not go into, before anything is taken. Makes nothing."""
    row = await db.get(DrukArmySettings, actor.user.id)
    if row is not None and row.folder_kind == "picked":
        await _picked_root(db, actor, row.folder_id)


async def _picked_root(db: AsyncSession, actor: FolderActor, folder_id: int | None) -> LibraryFolder:
    try:
        folder = await get_writable_folder(db, folder_id, actor)
    except HTTPException:
        folder = None
    if folder is None:
        raise _unwritable()
    await _refuse_unwritable_share(folder)
    return folder


async def _refuse_unwritable_share(folder: LibraryFolder) -> None:
    if folder.is_external:
        try:
            await asyncio.to_thread(external_directory, folder)
        except HTTPException as e:
            raise _unwritable() from e


def _unwritable() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "drukarmy_folder_unwritable",
            "message": "BamDude cannot write to the folder you chose for PrintArmy files. "
            "Choose another one in Settings.",
        },
    )


async def _root(db: AsyncSession, actor: FolderActor) -> LibraryFolder:
    """The folder the products' folders are made in; made when there is none yet."""
    row = await db.get(DrukArmySettings, actor.user.id)
    kind = row.folder_kind if row else "own"
    if kind == "picked":
        return await _picked_root(db, actor, row.folder_id)
    folder = await _found_root(db, actor, kind)
    if folder is None:
        owner = actor.user.id if kind == "own" else None
        folder = LibraryFolder(name=_root_name(), created_by_id=owner, shared=owner is None)
        db.add(folder)
        await db.flush()
    if row is None or row.folder_id != folder.id:
        await _remember_root(db, actor, kind, folder)
    return folder


async def _found_root(db: AsyncSession, actor: FolderActor, kind: str) -> LibraryFolder | None:
    """The person's own folder, or the farm's shared one: remembered, else by its name."""
    shared = kind == "shared"
    remembered = select(DrukArmySettings.folder_id).where(
        DrukArmySettings.folder_kind == kind, DrukArmySettings.folder_id.isnot(None)
    )
    if not shared:
        remembered = remembered.where(DrukArmySettings.user_id == actor.user.id)
    fits = LibraryFolder.is_external.is_(False)
    known = await db.scalars(
        select(LibraryFolder).where(LibraryFolder.id.in_(remembered), fits).order_by(LibraryFolder.id)
    )
    for folder in known:
        if folder.shared if shared else owns(folder, actor.user):
            return folder
    whose = LibraryFolder.shared.is_(True) if shared else LibraryFolder.created_by_id == actor.user.id
    named = await db.scalars(
        select(LibraryFolder).where(LibraryFolder.parent_id.is_(None), fits, whose).order_by(LibraryFolder.id)
    )
    names = {name.casefold() for name in _ROOT_NAMES.values()}
    # The person's own one is the private one: what they share with everyone is «shared».
    return next((f for f in named if f.name.strip().casefold() in names and bool(f.shared) is shared), None)


# --- A product's folder -------------------------------------------------------------------


async def place(
    db: AsyncSession,
    actor: FolderActor,
    da_product: DrukArmyProduct,
    da_variant: DrukArmyVariant | None,
    *,
    name: str,
    variant_name: str | None = None,
) -> LibraryFolder:
    """The folder of a product (``name``), or of its variant inside it, under this person's root."""
    root = await _root(db, actor)
    folder = await _product_folder(db, actor, root, root, da_product, None, name)
    if da_variant is not None:
        folder = await _product_folder(db, actor, root, folder, da_product, da_variant, variant_name or "")
    return folder


async def variant_folders(db: AsyncSession, folder_id: int) -> set[int]:
    """The folders of the variants of the product whose own folder this is, under the same root."""
    own = aliased(DrukArmyFolder)
    return set(
        await db.scalars(
            select(DrukArmyFolder.folder_id)
            .join(
                own,
                (own.root_folder_id == DrukArmyFolder.root_folder_id)
                & (own.da_product_id == DrukArmyFolder.da_product_id),
            )
            .where(own.folder_id == folder_id, own.da_variant_id.is_(None), DrukArmyFolder.da_variant_id.is_not(None))
        )
    )


async def _product_folder(
    db: AsyncSession,
    actor: FolderActor,
    root: LibraryFolder,
    parent: LibraryFolder,
    da_product: DrukArmyProduct,
    da_variant: DrukArmyVariant | None,
    name: str,
) -> LibraryFolder:
    variant_id = da_variant.id if da_variant else None
    known = await db.scalars(
        select(LibraryFolder)
        .join(DrukArmyFolder, DrukArmyFolder.folder_id == LibraryFolder.id)
        .where(
            DrukArmyFolder.root_folder_id == root.id,
            DrukArmyFolder.da_product_id == da_product.id,
            DrukArmyFolder.da_variant_id.is_(None)
            if variant_id is None
            else DrukArmyFolder.da_variant_id == variant_id,
        )
        .order_by(DrukArmyFolder.id.desc())
    )
    folder = next((candidate for candidate in known if can_write_folder(candidate, actor)), None)
    if folder is None:
        folder = await _make(db, parent, _component(name, da_product.code))
        db.add(
            DrukArmyFolder(
                root_folder_id=root.id, da_product_id=da_product.id, da_variant_id=variant_id, folder_id=folder.id
            )
        )
        await db.flush()
    if da_product.product_id is not None:
        await _link(db, folder.id, da_product.product_id)
    return folder


async def _make(db: AsyncSession, parent: LibraryFolder, name: str) -> LibraryFolder:
    if parent.is_external:
        # A directory has one name there, and a scan may have made its row already.
        scanned = await db.scalar(
            select(LibraryFolder)
            .where(LibraryFolder.parent_id == parent.id, LibraryFolder.name == name)
            .order_by(LibraryFolder.id)
        )
        if scanned is not None:
            return scanned
        folder = await make_external_subfolder(parent, name, exist_ok=True)
    else:
        folder = LibraryFolder(name=name, parent_id=parent.id, created_by_id=parent.created_by_id, shared=parent.shared)
    db.add(folder)
    await db.flush()
    return folder


async def _link(db: AsyncSession, folder_id: int, product_id: int) -> None:
    """What is sliced or assembled in the folder joins the product by itself."""
    folder = await db.scalar(
        select(LibraryFolder)
        .where(LibraryFolder.id == folder_id)
        .options(selectinload(LibraryFolder.products))
        .execution_options(populate_existing=True)
    )
    linked = {product.id for product in folder.products}
    if product_id not in linked:
        await apply_folder_products(db, folder_id=folder_id, product_ids=sorted(linked | {product_id}))


# --- A folder is deleted ----------------------------------------------------------------------


async def detach_folders(db: AsyncSession, folder_ids: Iterable[int]) -> None:
    """Folders about to go: the next file makes its place anew, and whoever had picked one of
    them is back to their own folder – never in the farm's shared one without a word."""
    ids = sorted(set(folder_ids))
    if not ids:
        return
    await db.execute(
        delete(DrukArmyFolder).where(or_(DrukArmyFolder.folder_id.in_(ids), DrukArmyFolder.root_folder_id.in_(ids)))
    )
    chose = DrukArmySettings.folder_id.in_(ids)
    await db.execute(
        update(DrukArmySettings).where(chose, DrukArmySettings.folder_kind == "picked").values(folder_kind="own")
    )
    await db.execute(update(DrukArmySettings).where(chose).values(folder_id=None))
