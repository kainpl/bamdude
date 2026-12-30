"""Which picture a product part shows (spec part-thumbnails §8.6, §10-§12.3; plan E4).

One module owns the question, whole:

* the only WRITER of a part's picture choice (``product_parts.image_*``) and of the photos under
  ``products/<id>/part-images/`` (task 29);
* the only READER of the effective picture (``resolve``), of the editor's state and of the
  candidates (task 28). The name -> part mapping is decided at READ time from the file metadata
  (spec §10.1): nothing here caches a resolution, so a merge, a split or a new alias changes the
  picture without a write;
* the change COLLECTOR (this part). ``mark_changed`` gathers product ids on the session and the
  WebSocket event ``part_images_changed {product_ids}`` goes after the ROOT commit, never after a
  rollback or a session closed without a commit. The event says ``images_only`` when every mark of
  the transaction was a picture-only door's (spec procurement-stock-images R3): the clients then
  refresh the pictures alone and leave the stock and order figures as they are. Photo files
  written for the transaction are removed if it does not land; files it replaced are removed only once it has. The render writer
  says what it changed through ``mark_renders_changed`` in its OWN transaction, before its commit
  -- never from a background session: in the tests every session shares one connection, and
  closing any of them rolls back everyone's work (plan E4, D5).

The event order SQLAlchemy 2.0.51 gives, measured (plan E4, D6): a savepoint release fires
``after_commit`` while ``in_nested_transaction()`` is still true; a savepoint rollback ends in
``after_soft_rollback(nested)``; a root rollback and a close without a commit both end the root
transaction without a root ``after_commit``. A savepoint ends through commit, rollback or its
context manager -- a direct synchronous ``close()`` of the nested transaction rolls its SQL back
without ``after_soft_rollback`` and would leave its marks behind; nothing calls that, and
``AsyncSessionTransaction`` offers no such method.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import inspect
import io
import logging
import os
import posixpath
import re
import shutil
import zipfile
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, ImageOps, JpegImagePlugin
from pydantic import BaseModel
from sqlalchemy import event, exists, select
from sqlalchemy.orm import Session, selectinload
from starlette.responses import Response

from backend.app.core.config import settings
from backend.app.models.library import LibraryFile
from backend.app.models.plate_render import PlateRender, PlateRenderObject
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.schemas.part_image import (
    INT32_MAX,
    ImageChoice,
    InstanceImageRef,
    InstanceKey,
    PartImageCandidateOut,
    PartImageRef,
    PhotoState,
    PinState,
)
from backend.app.services import part_stock
from backend.app.services.part_names import tally_objects
from backend.app.services.part_render_protocol import ID_MAX, RENDERED, RENDERER_VERSION, SMALL_SIZE
from backend.app.services.preview_artifacts import disk
from backend.app.services.product_composition import part_index, part_sources, plate_objects, recipes_for_products
from backend.app.services.product_facets import SQL_CHUNK, id_chunks
from backend.app.services.product_files import attachment_limit, linked, product_part_images_dir

logger = logging.getLogger(__name__)

EVENT = "part_images_changed"
_STATE = "part_images.pending"
_SHUTDOWN_GRACE_SECONDS = 5.0

_listeners: list[Callable[[set[tuple[str, int]]], None]] = []
_tasks: set[asyncio.Task] = set()


@dataclass
class _Pending:
    products: set[int] = field(default_factory=set)
    structural: set[int] = field(default_factory=set)  # the products a mark said more than the picture of
    render_keys: set[tuple[str, int]] = field(default_factory=set)
    after_commit: list[Path] = field(default_factory=list)
    on_rollback: list[Path] = field(default_factory=list)
    marks: dict = field(default_factory=dict)  # savepoint -> the state when it opened


def _sync(db) -> Session:
    return getattr(db, "sync_session", db)


def _pending(db) -> _Pending:
    info = _sync(db).info
    state = info.get(_STATE)
    if state is None:
        state = info[_STATE] = _Pending()
    return state


def mark_changed(db, product_ids: Iterable[int | None], images_only: bool = False) -> None:
    """Spec §12.3: these products' pictures (or candidates) may change with this transaction.

    ``images_only`` -- the caller changes nothing but the picture (spec procurement-stock-images R3):
    only the doors tests/unit/test_part_images_pure_doors.py lists may say so. One mark without it
    makes the whole transaction's event a full one, in whatever order the marks came.
    """
    ids = {int(i) for i in product_ids if i is not None}
    state = _pending(db)
    state.products |= ids
    if not images_only:
        state.structural |= ids


def unlink_after_commit(db, path: Path) -> None:
    """Remove ``path`` (a photo, or a product's ``part-images`` directory) once the transaction lands."""
    _pending(db).after_commit.append(path)


def unlink_on_rollback(db, path: Path) -> None:
    """``path`` was written for this transaction: remove it if the transaction does not land."""
    _pending(db).on_rollback.append(path)


def subscribe(listener: Callable[[set[tuple[str, int]]], None]) -> Callable[[], None]:
    """Hear the ``(file_sha256, plate_index)`` keys of committed render transitions (tests)."""
    _listeners.append(listener)
    return lambda: _listeners.remove(listener)


async def products_of_plates(db, keys: Iterable[tuple[str, int]]) -> set[int]:
    """Every product that links one of these plates -- through a file in the trash too."""
    wanted = set(keys)
    found: set[int] = set()
    hashes = sorted({sha for sha, _plate in wanted})
    for start in range(0, len(hashes), SQL_CHUNK):
        rows = await db.execute(
            select(ProductPlate.product_id, LibraryFile.file_hash, ProductPlate.plate_index)
            .join(LibraryFile, LibraryFile.id == ProductPlate.library_file_id)
            .where(LibraryFile.file_hash.in_(hashes[start : start + SQL_CHUNK]))
        )
        found |= {product_id for product_id, sha, plate in rows.all() if (sha, plate) in wanted}
    return found


async def mark_renders_changed(db, keys: Iterable[tuple[str, int]]) -> None:
    """The render writer's door (plan E4, D5): these plates' pictures change with this transaction.

    Called in the writer's own session, before its commit. A failed lookup never raises: it runs
    in a savepoint and costs the event, never the writer's transaction. ``begin_nested()`` flushes
    before it opens the savepoint, so the caller arrives with a valid unit of work -- the render
    writer's callers write through Core statements and have nothing pending.
    """
    wanted = {(sha, int(plate)) for sha, plate in keys}
    if not wanted:
        return
    _pending(db).render_keys |= wanted
    try:
        async with db.begin_nested():
            product_ids = await products_of_plates(db, wanted)
    except Exception:
        logger.exception("Products of %d changed plate render(s) were not read; no event for them", len(wanted))
        return
    mark_changed(db, product_ids, images_only=True)


async def mark_files_changed(db, library_file_ids: Iterable[int]) -> None:
    """A library file went to the trash, came back or changed: every product that links it."""
    product_ids: set[int] = set()
    for chunk in id_chunks(library_file_ids):
        rows = await db.execute(select(ProductPlate.product_id).where(ProductPlate.library_file_id.in_(chunk)))
        product_ids |= set(rows.scalars())
    mark_changed(db, product_ids)


def _spawn(coro) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        logger.warning("Part image follow-up dropped: no running event loop")
        return
    task = loop.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _remove_paths(paths: list[Path]) -> None:
    root = Path(settings.products_dir).resolve()
    for path in paths:
        try:
            if root not in path.resolve().parents:
                logger.warning("Part image cleanup refused a path outside the products root: %s", path.name)
                continue
            if path.is_dir():
                if path.name == "part-images":
                    shutil.rmtree(path)
                elif not any(path.iterdir()):  # a merged product's attachments, gone one by one before it
                    path.rmdir()
            else:
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Part image file %s was not removed: %s", path.name, type(exc).__name__)


def _remove_later(paths: list[Path]) -> None:
    if paths:  # owned (D21): a cancelled shutdown still waits for a removal already running
        _spawn(disk(_remove_paths, list(paths)))


async def _broadcast(product_ids: list[int], images_only: bool) -> None:
    from backend.app.core.websocket import ws_manager

    data: dict = {"product_ids": product_ids}
    if images_only:  # absent otherwise: an old client and a full event read the same
        data["images_only"] = True
    try:
        await ws_manager.broadcast({"type": EVENT, "data": data})
    except Exception:
        logger.exception("Part image event for %d product(s) was not sent", len(product_ids))


@event.listens_for(Session, "after_transaction_create")
def _savepoint_opened(session, transaction) -> None:
    if transaction.nested:
        state = _pending(session)
        state.marks[transaction] = (
            frozenset(state.products),
            frozenset(state.structural),
            frozenset(state.render_keys),
            len(state.after_commit),
            len(state.on_rollback),
        )


@event.listens_for(Session, "after_soft_rollback")
def _savepoint_rolled_back(session, previous_transaction) -> None:
    if not previous_transaction.nested:
        return  # the root's end is handled in _root_ended, which runs first
    state = session.info.get(_STATE)
    mark = state.marks.pop(previous_transaction, None) if state is not None else None
    if mark is None:
        return
    products, structural, render_keys, kept_after, kept_rollback = mark
    state.products = set(products)
    state.structural = set(structural)
    state.render_keys = set(render_keys)
    del state.after_commit[kept_after:]
    doomed, state.on_rollback = state.on_rollback[kept_rollback:], state.on_rollback[:kept_rollback]
    _remove_later(doomed)


@event.listens_for(Session, "after_commit")
def _committed(session) -> None:
    if session.in_nested_transaction():
        return  # a savepoint released: its marks stay with the transaction around it
    state = session.info.pop(_STATE, None)
    if state is None:
        return
    _remove_later(state.after_commit)
    if state.render_keys:
        for listener in list(_listeners):
            try:
                listener(set(state.render_keys))
            except Exception:
                logger.exception("Part render change listener failed")  # never undoes a committed write
    if state.products:
        _spawn(_broadcast(sorted(state.products), images_only=not state.structural))


@event.listens_for(Session, "after_transaction_end")
def _root_ended(session, transaction) -> None:
    if transaction.parent is not None:
        return
    state = session.info.pop(_STATE, None)
    if state is not None:  # ended without a root commit -- a rollback or a close: nothing it wrote landed
        _remove_later(state.on_rollback)


async def drain() -> None:
    """Wait for every event and file removal already started (tests, shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


async def shutdown() -> None:
    """Lifespan end: let what started finish briefly, then cancel the rest."""
    try:
        await asyncio.wait_for(drain(), _SHUTDOWN_GRACE_SECONDS)
    except TimeoutError:
        for task in list(_tasks):
            task.cancel()
        await asyncio.gather(*list(_tasks), return_exceptions=True)


PHOTO_NAME = re.compile(r"[0-9a-f]{32}\.(png|jpg|webp)\Z")
_PREFERRED = ("toolpath", "model")  # over top_mask, across every source (spec §10.2, step 3)
_SHA = re.compile(r"[0-9a-f]{64}\Z")
# E3's result directory name (part_renders._RESULT_NAME; not imported -- part_renders imports this module).
# A row whose result_dir is anything else (a restored or tampered database) has no result and never
# becomes a served path (E4 final review).
_RESULT_DIR = re.compile(r"[0-9a-f]{32}\Z")


def small_photo_name(name: str) -> str:
    return name.split(".", 1)[0] + ".sm.png"


@dataclass(frozen=True)
class _Render:
    render_id: int
    file_sha256: str
    plate_index: int
    status: str
    result_dir: str | None
    objects: dict  # identify_id -> (method, reason)


@dataclass
class _Plate:
    file: LibraryFile
    plate_index: int
    names: dict[int, str]  # identify_id -> name_key, sibling-folded over the whole plate
    owners: dict[int, int]  # identify_id -> the part it resolves to


@dataclass
class _Snapshot:
    parts: dict[int, ProductPart]
    products: dict[int, Product]
    sources: dict[int, list[_Plate]]  # part id -> its plates, in part_sources' order (files outside the trash)
    plates: dict[tuple[int, int, int], _Plate]  # (product id, file id, plate index)
    files: dict[int, LibraryFile]  # every file named, a trashed pin's too
    renders: dict[tuple[str, int], _Render]


@dataclass(frozen=True)
class _Effective:
    ref: PartImageRef
    lg: Path | None = None
    sm: Path | None = None


def _chunks(values: Iterable) -> Iterable[list]:
    ordered = sorted(set(values))
    for start in range(0, len(ordered), SQL_CHUNK):
        yield ordered[start : start + SQL_CHUNK]


async def _renders(db, hashes: Iterable[str]) -> dict[tuple[str, int], _Render]:
    rows = []
    for chunk in _chunks(h for h in hashes if h and _SHA.fullmatch(h)):
        rows += (
            await db.execute(
                select(
                    PlateRender.id,
                    PlateRender.file_sha256,
                    PlateRender.plate_index,
                    PlateRender.status,
                    PlateRender.result_dir,
                ).where(PlateRender.file_sha256.in_(chunk), PlateRender.renderer_version == RENDERER_VERSION)
            )
        ).all()
    result_dirs = {r.id: r.result_dir if r.result_dir and _RESULT_DIR.fullmatch(r.result_dir) else None for r in rows}
    objects: dict[int, dict] = {}
    for chunk in id_chunks(r.id for r in rows if result_dirs[r.id]):
        for o in (
            await db.execute(
                select(
                    PlateRenderObject.render_id,
                    PlateRenderObject.identify_id,
                    PlateRenderObject.method,
                    PlateRenderObject.reason,
                ).where(PlateRenderObject.render_id.in_(chunk))
            )
        ).all():
            objects.setdefault(o.render_id, {})[o.identify_id] = (o.method, o.reason)
    return {
        (r.file_sha256, r.plate_index): _Render(
            r.id, r.file_sha256, r.plate_index, r.status, result_dirs[r.id], objects.get(r.id, {})
        )
        for r in rows
    }


async def _load(db, part_ids: Iterable[int]) -> _Snapshot:
    """Everything a set of parts' pictures stands on, in a fixed number of statements.

    ``populate_existing``: a route that just merged or deleted a part answers through here,
    and a collection loaded before its flush would still hold the gone row -- whose aliases
    would then claim the survivor's objects (plan E4, task 28).
    """
    parts: dict[int, ProductPart] = {}
    for chunk in id_chunks(part_ids):
        rows = await db.execute(
            select(ProductPart).where(ProductPart.id.in_(chunk)).execution_options(populate_existing=True)
        )
        parts.update((p.id, p) for p in rows.scalars())
    products: dict[int, Product] = {}
    for chunk in id_chunks(p.product_id for p in parts.values()):
        rows = await db.execute(
            select(Product)
            .options(selectinload(Product.plates), selectinload(Product.parts))
            .where(Product.id.in_(chunk))
            .execution_options(populate_existing=True)
        )
        products.update((p.id, p) for p in rows.scalars())
    recipes = await recipes_for_products(db, products.values())
    files: dict[int, LibraryFile] = {}
    sources: dict[int, list[_Plate]] = {}
    plates: dict[tuple[int, int, int], _Plate] = {}
    for product_id, rows in recipes.items():
        index = part_index(products[product_id].parts)
        by_plate_id: dict[int, _Plate] = {}
        for plate, file, _recipe in rows:
            files[file.id] = file
            names = {
                identify_id: tally.name_key
                for tally in tally_objects(plate_objects(file.file_metadata, plate.plate_index))
                for identify_id in tally.identify_ids
            }
            entry = _Plate(
                file=file,
                plate_index=plate.plate_index,
                names=names,
                owners={i: index[key].id for i, key in names.items() if key in index},
            )
            by_plate_id[plate.id] = entry
            plates[(product_id, file.id, plate.plate_index)] = entry
        for part_id, found in part_sources(rows, lambda _file: True).items():
            sources[part_id] = [by_plate_id[s.plate_id] for s in found]
    pinned = {p.image_file_id for p in parts.values() if p.image_source == "instance" and p.image_file_id is not None}
    for chunk in id_chunks(pinned - files.keys()):
        files.update(
            (f.id, f) for f in (await db.execute(select(LibraryFile).where(LibraryFile.id.in_(chunk)))).scalars()
        )
    renders = await _renders(db, (f.file_hash for f in files.values()))
    return _Snapshot(parts, products, sources, plates, files, renders)


def _render_v(render: _Render, identify_id: int) -> str:
    return hashlib.sha256(f"{render.render_id}:{render.result_dir}:{identify_id}".encode()).hexdigest()[:12]


def _instance(render: _Render | None, identify_id: int) -> tuple[str, str | None] | None:
    """``(status, v)`` of one object's picture -- ready / pending / missing / skipped -- or ``None``
    when none will come (no row, or a failed / unavailable plate without a result)."""
    if render is None:
        return None
    if render.result_dir is None:
        return ("pending", None) if render.status == "pending" else None
    method, _reason = render.objects.get(identify_id, ("missing", None))
    if method in RENDERED:
        return "ready", _render_v(render, identify_id)
    return method, None


def _render_paths(render: _Render, identify_id: int) -> tuple[Path, Path]:
    from backend.app.services.part_renders import result_path  # part_renders imports this module

    directory = result_path(
        Path(settings.part_renders_dir), render.file_sha256, RENDERER_VERSION, render.plate_index, render.result_dir
    )
    return directory / f"{identify_id}.lg.png", directory / f"{identify_id}.sm.png"


def _render_effective(render: _Render, identify_id: int) -> _Effective:
    lg, sm = _render_paths(render, identify_id)
    return _Effective(PartImageRef(kind="render", status="ready", v=_render_v(render, identify_id)), lg=lg, sm=sm)


def _pin(part: ProductPart, snap: _Snapshot) -> tuple[PinState, _Effective | None]:
    """Spec §10.2 / §10.4, in this order: unlinked, trashed, gone, someone else's, not rendered."""
    file = snap.files.get(part.image_file_id)
    product = snap.products.get(part.product_id)
    if file is None or product is None or all(pp.library_file_id != file.id for pp in product.plates):
        return PinState(valid=False, reason="file_unlinked"), None
    if file.deleted_at is not None:
        return PinState(valid=False, reason="file_trashed"), None
    plate = snap.plates.get((part.product_id, file.id, part.image_plate_index))
    if plate is None or part.image_identify_id not in plate.names:
        return PinState(valid=False, reason="object_gone"), None
    if plate.owners.get(part.image_identify_id) != part.id:
        return PinState(valid=False, reason="not_this_part"), None
    render = snap.renders.get((file.file_hash, part.image_plate_index))
    state = _instance(render, part.image_identify_id)
    if state is None or state[0] != "ready":
        return PinState(valid=False, reason="not_rendered"), None
    return PinState(valid=True), _render_effective(render, part.image_identify_id)


def _auto(part: ProductPart, snap: _Snapshot) -> _Effective | None:
    """Spec §10.2: sources in order, instances by id, toolpath / model before top_mask, else pending."""
    fallback: _Effective | None = None
    waiting = False
    for plate in snap.sources.get(part.id, []):
        render = snap.renders.get((plate.file.file_hash, plate.plate_index))
        if render is not None and render.result_dir is None:
            waiting = waiting or render.status == "pending"
            continue
        for identify_id in sorted(i for i, owner in plate.owners.items() if owner == part.id):
            state = _instance(render, identify_id)
            if state is None or state[0] != "ready":
                continue
            if render.objects[identify_id][0] in _PREFERRED:
                return _render_effective(render, identify_id)
            fallback = fallback or _render_effective(render, identify_id)
    if fallback is not None:
        return fallback
    if waiting:
        return _Effective(PartImageRef(kind="render", status="pending", v=None))
    return None


def _photo_path(part: ProductPart) -> Path | None:
    if part.image_source != "photo" or not part.image_photo or not PHOTO_NAME.fullmatch(part.image_photo):
        return None
    return product_part_images_dir(part.product_id) / part.image_photo


async def _photos_present(parts: Iterable[ProductPart]) -> dict[int, bool]:
    wanted = {p.id: path for p in parts if (path := _photo_path(p)) is not None}
    if not wanted:
        return {}
    return await disk(lambda: {pid: path.is_file() for pid, path in wanted.items()})  # one owned hop (D16, D21)


async def without_photo(parts: Iterable[ProductPart]) -> set[int]:
    """The parts whose chosen photo is not on the disk."""
    chosen = [part for part in parts if part.image_source == "photo"]
    present = await _photos_present(chosen)
    return {part.id for part in chosen if not present.get(part.id)}


def _effective(part: ProductPart, snap: _Snapshot, present: dict[int, bool]) -> _Effective | None:
    photo = _photo_path(part)
    if photo is not None and present.get(part.id):
        return _Effective(
            PartImageRef(kind="photo", status="ready", v=part.image_photo),
            lg=photo,
            sm=photo.with_name(small_photo_name(photo.name)),
        )
    if part.image_source == "instance" and part.kind == "printed":
        _state, pinned = _pin(part, snap)
        if pinned is not None:
            return pinned
    return _auto(part, snap)


def _choice(part: ProductPart, snap: _Snapshot, present: dict[int, bool]) -> ImageChoice:
    if part.image_source == "instance" and part.image_file_id is not None:
        return ImageChoice(
            source="instance",
            instance=InstanceKey(
                library_file_id=part.image_file_id,
                plate_index=part.image_plate_index,
                identify_id=part.image_identify_id,
            ),
            pin=_pin(part, snap)[0],
        )
    if part.image_source == "photo":
        return ImageChoice(source="photo", photo=PhotoState(present=present.get(part.id, False)))
    return ImageChoice(source="auto")


async def _answers(db, part_ids: Iterable[int], *, editor: bool):
    snap = await _load(db, part_ids)
    present = await _photos_present(snap.parts.values())
    effective = {pid: _effective(part, snap, present) for pid, part in snap.parts.items()}
    choices = {pid: _choice(part, snap, present) for pid, part in snap.parts.items()} if editor else {}
    return effective, choices


async def resolve(db, part_ids: Iterable[int]) -> dict[int, PartImageRef | None]:
    """Spec §10.2: every part's effective picture, in a fixed number of statements."""
    effective, _choices = await _answers(db, part_ids, editor=False)
    return {pid: (e.ref if e is not None else None) for pid, e in effective.items()}


async def metadata(db, part_ids: Iterable[int]) -> dict[int, tuple[int, PartImageRef | None]]:
    """The batch read's answer (spec procurement-stock-images R4): ``(product id, picture)`` per part.

    ``resolve``'s own path, keeping the product of the very row the picture was decided from -- two
    reads would let a deleted part's id name another part in between. A part not found is absent.
    Unlike ``fill``, nothing here is best effort: a failure is the request's.
    """
    snap = await _load(db, part_ids)
    present = await _photos_present(snap.parts.values())
    answers = {}
    for pid, part in snap.parts.items():
        found = _effective(part, snap, present)
        answers[pid] = (part.product_id, found.ref if found is not None else None)
    return answers


async def editor_states(db, part_ids: Iterable[int]) -> dict[int, ImageChoice]:
    """Spec §10.4: the stored choice and whether its pin / photo still holds."""
    _effective_, choices = await _answers(db, part_ids, editor=True)
    return choices


async def instance_refs(
    db, keys: Iterable[tuple[int, int, int]]
) -> dict[tuple[int, int, int], InstanceImageRef | None]:
    """``(library_file_id, plate_index, identify_id) -> its picture`` -- files outside the trash only."""
    wanted = set(keys)
    files: dict[int, LibraryFile] = {}
    for chunk in id_chunks(k[0] for k in wanted):
        files.update(
            (f.id, f)
            for f in (
                await db.execute(select(LibraryFile).where(LibraryFile.id.in_(chunk), LibraryFile.deleted_at.is_(None)))
            ).scalars()
        )
    renders = await _renders(db, (f.file_hash for f in files.values()))
    out: dict[tuple[int, int, int], InstanceImageRef | None] = {}
    for key in wanted:
        file_id, plate_index, identify_id = key
        file = files.get(file_id)
        state = _instance(renders.get((file.file_hash, plate_index)), identify_id) if file is not None else None
        out[key] = (
            InstanceImageRef(
                library_file_id=file_id, plate_index=plate_index, identify_id=identify_id, status=state[0], v=state[1]
            )
            if state is not None
            else None
        )
    return out


async def candidates(db, part_id: int, visible: Callable[[LibraryFile], bool]) -> list[PartImageCandidateOut] | None:
    """Spec §11.2: the part's instances on every linked plate outside the trash (plan E4, D18)."""
    snap = await _load(db, [part_id])
    part = snap.parts.get(part_id)
    if part is None:
        return None
    pinned = (
        (part.image_file_id, part.image_plate_index, part.image_identify_id)
        if part.image_source == "instance"
        else None
    )
    out: list[PartImageCandidateOut] = []
    for plate in snap.sources.get(part_id, []):
        render = snap.renders.get((plate.file.file_hash, plate.plate_index))
        shown = visible(plate.file)
        for identify_id in sorted(i for i, owner in plate.owners.items() if owner == part_id):
            method, reason = (
                render.objects.get(identify_id, ("missing", None))
                if render is not None and render.result_dir
                else (None, None)
            )
            state = _instance(render, identify_id)
            out.append(
                PartImageCandidateOut(
                    library_file_id=plate.file.id,
                    filename=plate.file.filename if shown else None,
                    hidden=not shown,
                    plate_index=plate.plate_index,
                    identify_id=identify_id,
                    method=method,
                    reason=reason,
                    plate_status=render.status if render is not None else "none",
                    v=state[1] if state is not None and state[0] == "ready" else None,
                    pinned=(plate.file.id, plate.plate_index, identify_id) == pinned,
                )
            )
    return out


def _existing(*paths: Path | None) -> Path | None:
    for path in paths:
        if path is not None and path.is_file():
            return path
    return None


async def image_file(db, part_id: int, size: str) -> tuple[Path, str] | None:
    """The file behind ``GET /product-parts/{id}/image``: ``(path, v)``; ``sm`` falls back to ``lg``.

    A part with its photo answers from its own row -- no product, file or plate is read for each <img>
    (E4 final review). A photo that is gone falls through to the render or the automatic pick, as
    ``resolve`` says (spec §10.2).
    """
    part = await db.get(ProductPart, part_id)
    photo = _photo_path(part) if part is not None else None
    if photo is not None:
        small = photo.with_name(small_photo_name(photo.name))
        path = await disk(_existing, small if size == "sm" else photo, photo)
        if path is not None:
            return path, part.image_photo
    effective = (await _answers(db, [part_id], editor=False))[0].get(part_id)
    if effective is None or effective.ref.status != "ready":
        return None
    path = await disk(_existing, effective.sm if size == "sm" else effective.lg, effective.lg)
    if path is None:
        logger.warning("Part %s picture %s is not on disk", part_id, effective.ref.kind)
        return None
    return path, effective.ref.v


async def instance_file(
    db, product_id: int, library_file_id: int, plate_index: int, identify_id: int, size: str
) -> tuple[Path, str] | None:
    """One object's picture of a plate the product links (spec §11.1); anything else is ``None`` (one 404)."""
    linked = await db.scalar(
        select(
            exists().where(
                ProductPlate.product_id == product_id,
                ProductPlate.library_file_id == library_file_id,
                ProductPlate.plate_index == plate_index,
            )
        )
    )
    file = await db.get(LibraryFile, library_file_id) if linked else None
    if file is None or file.deleted_at is not None:
        return None
    render = (await _renders(db, [file.file_hash])).get((file.file_hash, plate_index))
    state = _instance(render, identify_id)
    if state is None or state[0] != "ready":
        return None
    lg, sm = _render_paths(render, identify_id)
    path = await disk(_existing, sm if size == "sm" else lg, lg)
    return (path, state[1]) if path is not None else None


@functools.cache
def part_image_shapes() -> dict[type[BaseModel], str]:
    """Spec §11.3: every wire shape that carries a part's picture, and where it names the part.

    ``id`` -- the part model itself; ``part_id`` -- a row naming a part; ``instance`` -- a plate
    object (its file and plate come from the enclosing ``plate``, which carries no picture of its
    own). Looked up through the MRO, so a subclass (``StockMovementRowOut``) is covered. Built
    lazily: schemas/stock.py imports a service, and services must not import schemas at load time
    in an order that can close a cycle. The structural guard (tests/unit/test_part_image_shapes.py)
    fails on a new shape that names a part and is neither here nor explained in its allowlist.
    """
    from backend.app.schemas import finished_stock, listing, print_groups, product, product_merge, project

    return {
        product.ProductPartResponse: "id",
        product_merge.MergePartOut: "id",
        product.PlateYieldEntry: "part_id",
        product.StockBalanceOut: "part_id",
        product.StockMovementOut: "part_id",
        project.PartFiguresOut: "part_id",
        project.LinePurchasedPartOut: "part_id",
        project.DroppedPartOut: "part_id",
        project.PlanPartCount: "part_id",
        project.PartStateOut: "part_id",
        project.ProcurementOut: "part_id",
        finished_stock.StockItemPartOut: "part_id",
        finished_stock.StockJournalRow: "part_id",
        listing.ProductPartRow: "part_id",
        print_groups.PrintGroupPart: "part_id",
        product.PlateUnassignedEntry: "instance",
        product.PlateRecipeResponse: "plate",
    }


def _kind(value: BaseModel) -> str | None:
    shapes = part_image_shapes()
    for cls in type(value).__mro__:
        if cls in shapes:
            return shapes[cls]
    return None


def _collect(value, plate, parts: list, instances: list) -> None:
    if isinstance(value, BaseModel):
        kind = _kind(value)
        if kind == "plate":
            plate = (value.library_file_id, value.plate_index)
        elif kind == "id":
            parts.append((value, value.id))
        elif kind == "part_id" and value.part_id is not None:
            parts.append((value, value.part_id))
        elif kind == "instance" and plate is not None and value.identify_id is not None:
            instances.append((value, (*plate, value.identify_id)))
        for name in type(value).model_fields:
            _collect(getattr(value, name), plate, parts, instances)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, plate, parts, instances)
    elif isinstance(value, dict):
        for item in value.values():
            _collect(item, plate, parts, instances)


async def fill(db, payload, *, editor: bool = False) -> None:
    """Spec §11.3: give every part and plate object in ``payload`` its picture, in ONE read."""
    parts: list = []
    instances: list = []
    _collect(payload, None, parts, instances)
    if parts:
        effective, choices = await _answers(db, {pid for _obj, pid in parts}, editor=editor)
        for obj, pid in parts:
            found = effective.get(pid)
            obj.image = found.ref if found is not None else None
            if editor and _kind(obj) == "id":
                obj.image_choice = choices.get(pid)
    if instances:
        found = await instance_refs(db, {key for _obj, key in instances})
        for obj, key in instances:
            obj.image = found.get(key)


def attach(fn=None, *, editor: bool = False):
    """Mark a route whose answer shows parts: after the handler, ``fill`` its answer (plan E4, D4).

    ``editor`` also fills ``image_choice`` (spec §10.4) -- the product page and the part's doors.
    A ``Response`` passes through untouched. The route-coverage guard reads ``__part_images__``.
    The session is found through the endpoint's own signature: FastAPI passes it by name, a caller
    that invokes the endpoint directly (the lock-order tests) passes it by position. Best effort: a
    lookup that fails is logged and leaves the pictures ``None``; it never fails the route.
    """

    def wrap(endpoint):
        signature = inspect.signature(endpoint)

        @functools.wraps(endpoint)
        async def run(*args, **kwargs):
            result = await endpoint(*args, **kwargs)
            if not isinstance(result, Response):
                db = signature.bind_partial(*args, **kwargs).arguments["db"]
                await db.flush()  # the route's own writes: a failure there is the route's, never swallowed
                try:
                    # Best effort (E4 final review), in a savepoint so a failed lookup leaves the transaction
                    # usable: the answer goes without its pictures, the write the route made still lands.
                    async with db.begin_nested():
                        await fill(db, result, editor=editor)
                except Exception:
                    logger.exception("Part pictures left out of the answer of %s", endpoint.__name__)
            return result

        run.__part_images__ = "editor" if editor else "image"
        return run

    return wrap(fn) if fn is not None else wrap


# The format Pillow reports -> the stored extension. ``MPO`` is a JPEG whose MPF segment carries a second
# image (most camera and many phone JPEGs): a JPEG photo all the same (E4 final review).
PHOTO_FORMATS = {"PNG": "png", "JPEG": "jpg", "MPO": "jpg", "WEBP": "webp"}
# The decoders an uploaded photo is opened with (``formats=``), so no other Pillow plugin ever parses its
# bytes. There is no "MPO" opener: the JPEG decoder answers it.
_PILLOW_FORMATS = ("PNG", "JPEG", "WEBP")
PHOTO_MAX_PIXELS = 40_000_000
PHOTO_MEMBER_ROOT = "part-images"


class _PhotoRefused(Exception):
    def __init__(self, too_many_pixels: bool = False, too_large: bool = False):
        super().__init__()
        self.too_many_pixels = too_many_pixels
        self.too_large = too_large


def _photo_files(directory: Path, name_or_stem: str) -> list[Path]:
    """Every file one stored photo can consist of: its original under any accepted extension
    and its small copy -- what a cleanup removes, whatever got written."""
    stem = name_or_stem.split(".", 1)[0]
    return [directory / f"{stem}.{ext}" for ext in dict.fromkeys(PHOTO_FORMATS.values())] + [
        directory / f"{stem}.sm.png"
    ]


def _unlink_all(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Rejected part photo file %s was not removed: %s", path.name, type(exc).__name__)


def _saved_again(source: Image.Image, upright: Image.Image, ext: str) -> bytes:
    """The photo saved again in its own format: its pixels and its colour profile, nothing else (spec §31).

    EXIF (GPS, the camera's serial), XMP, IPTC, comments and text chunks are not carried over by
    construction -- ``info`` is emptied, and only the profile (and a PNG's transparency, which is
    pixels) are handed to the encoder. A JPEG keeps its own quantisation tables and sampling, so it
    keeps its quality and roughly its size; only its first image is a photo (an MPO's second is not)."""
    options: dict = {}
    if "icc_profile" in upright.info:
        options["icc_profile"] = upright.info["icc_profile"]
    if ext == "png" and "transparency" in upright.info:
        options["transparency"] = upright.info["transparency"]
    upright.info = {}
    if ext == "jpg":
        fmt = "JPEG"
        options.update(qtables=source.quantization, subsampling=JpegImagePlugin.get_sampling(source), optimize=True)
    elif ext == "webp":
        fmt = "WEBP"
        options["quality"] = 92
    else:
        fmt = "PNG"
    buffer = io.BytesIO()
    upright.save(buffer, fmt, **options)
    return buffer.getvalue()


def _write_photo(content: bytes, directory: Path, stem: str) -> str:
    """Validate, then write one photo and its small copy (a thread); returns the extension.

    The photo is not kept as sent: it is turned upright and saved again without its metadata
    (:func:`_saved_again`), and what was saved must still fit the cap an import asks of it -- or
    a product export would lose the photo on the way into another farm.

    All or nothing: nothing is written before the bytes are known to be a photo, and a write that
    fails part way removes what this call wrote before the error goes on (consilium E4-R2)."""
    try:
        with Image.open(io.BytesIO(content), formats=_PILLOW_FORMATS) as probe:
            fmt, (width, height) = probe.format, probe.size
    except Image.DecompressionBombError as exc:
        raise _PhotoRefused(too_many_pixels=True) from exc
    except (OSError, ValueError, SyntaxError) as exc:
        raise _PhotoRefused() from exc
    ext = PHOTO_FORMATS.get(fmt or "")
    if ext is None:
        raise _PhotoRefused()
    if width * height > PHOTO_MAX_PIXELS:
        raise _PhotoRefused(too_many_pixels=True)
    try:
        with Image.open(io.BytesIO(content), formats=_PILLOW_FORMATS) as image:
            image.load()  # a truncated file is refused before anything is written
            upright = ImageOps.exif_transpose(image)
            profile = upright.info.get("icc_profile")
            photo = _saved_again(image, upright, ext)
            small = upright
            small.thumbnail((SMALL_SIZE, SMALL_SIZE))
            if small.mode not in ("RGB", "RGBA"):
                small = small.convert("RGBA")
            buffer = io.BytesIO()
            small.save(buffer, "PNG", **({"icc_profile": profile} if profile else {}))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise _PhotoRefused() from exc
    if len(photo) > attachment_limit():
        raise _PhotoRefused(too_large=True)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        (directory / f"{stem}.{ext}").write_bytes(photo)
        (directory / f"{stem}.sm.png").write_bytes(buffer.getvalue())
    except BaseException:
        _unlink_all(_photo_files(directory, stem))
        raise
    return ext


async def _store_photo(db, product_id: int, content: bytes) -> str:
    """Write a photo for this transaction and own the write to its end (consilium E4-R2).

    The thread runs under ``preview_artifacts.disk``: a cancelled caller still waits for it, so
    nothing it writes can land after the caller -- or the rollback behind it -- has cleaned up.
    Whatever ends the write without a name (a refusal, a disk error, a cancellation) removes
    every file of the stem before it goes on, so a caller that catches the error and commits
    keeps nothing of it. A photo that was written belongs to the transaction: removed again if
    the transaction does not land, kept if it does. The part's previous photo is not touched here.
    """
    directory = product_part_images_dir(product_id)
    stem = uuid4().hex
    files = _photo_files(directory, stem)
    for path in files:
        unlink_on_rollback(db, path)
    try:
        ext = await disk(_write_photo, content, directory, stem)
    except BaseException:
        await disk(_unlink_all, files)
        raise
    return f"{stem}.{ext}"


async def _locked(db, part_id: int) -> ProductPart:
    """Spec §10.3: the part row only -- the product gate is not taken (plan E4, D12)."""
    part = await part_stock.lock_part(db, part_id)
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")
    return part


def _drop_photo(db, part: ProductPart) -> None:
    if part.image_photo and PHOTO_NAME.fullmatch(part.image_photo):
        directory = product_part_images_dir(part.product_id)
        unlink_after_commit(db, directory / part.image_photo)
        unlink_after_commit(db, directory / small_photo_name(part.image_photo))
    part.image_photo = None


def _clear_pin(part: ProductPart) -> None:
    part.image_file_id = part.image_plate_index = part.image_identify_id = None


async def set_choice(db, part_id: int, source: str, instance: InstanceKey | None) -> ProductPart:
    """``PUT /product-parts/{id}/image`` (spec §11.2): auto, or a pin on a ready candidate of the part."""
    part = await _locked(db, part_id)
    if source == "instance":
        if part.kind != "printed":
            raise HTTPException(status_code=422, detail="A purchased part has no plate objects to pin")
        if instance is None:
            raise HTTPException(status_code=422, detail="Choose the plate object to pin")
        key = (instance.library_file_id, instance.plate_index, instance.identify_id)
        offered = await candidates(db, part.id, lambda _file: True)
        if not any((c.library_file_id, c.plate_index, c.identify_id) == key and c.v is not None for c in offered or []):
            raise HTTPException(status_code=422, detail="This object cannot be pinned to this part")
        _drop_photo(db, part)
        part.image_source = "instance"
        part.image_file_id, part.image_plate_index, part.image_identify_id = key
    else:
        _drop_photo(db, part)
        _clear_pin(part)
        part.image_source = "auto"
    mark_changed(db, [part.product_id], images_only=True)
    await db.flush()
    return part


async def set_photo(db, part_id: int, content: bytes) -> ProductPart:
    """``POST /product-parts/{id}/image/photo``: the photo becomes the part's picture (spec §10.3).

    The photo is decoded and written BEFORE the part row is locked: on SQLite that lock is the database's
    write lock, and a 40 MP decode under it would stall every other writer (E4 final review). The file is
    the transaction's from the start, so a part that went meanwhile leaves nothing behind.
    """
    if len(content) > attachment_limit():
        raise HTTPException(status_code=413, detail=f"A photo may be at most {attachment_limit()} bytes")
    product_id = await db.scalar(select(ProductPart.product_id).where(ProductPart.id == part_id))
    if product_id is None:
        raise HTTPException(status_code=404, detail="Part not found")
    try:
        name = await _store_photo(db, product_id, content)
    except _PhotoRefused as refused:
        if refused.too_large:
            raise HTTPException(
                status_code=413,
                detail=f"Saved again without its metadata, the photo would be larger than {attachment_limit()} bytes",
            ) from refused
        if refused.too_many_pixels:
            raise HTTPException(
                status_code=422, detail=f"The photo may have at most {PHOTO_MAX_PIXELS} pixels"
            ) from refused
        raise HTTPException(status_code=422, detail="The photo must be a PNG, JPEG or WebP picture") from refused
    part = await _locked(db, part_id)
    if part.product_id != product_id:  # its product was merged into another; the photo is in this one's folder
        raise HTTPException(status_code=404, detail="Part not found")
    _drop_photo(db, part)
    _clear_pin(part)
    part.image_source, part.image_photo = "photo", name
    mark_changed(db, [part.product_id], images_only=True)
    await db.flush()
    return part


async def clear_photo(db, part_id: int) -> ProductPart:
    """``DELETE /product-parts/{id}/image/photo``: a photo choice goes back to auto; anything else stays."""
    part = await _locked(db, part_id)
    if part.image_source == "photo":
        _drop_photo(db, part)
        part.image_source = "auto"
        mark_changed(db, [part.product_id], images_only=True)
        await db.flush()
    return part


def forget_part(db, part: ProductPart) -> None:
    """The part is being deleted: its photo goes after the commit (spec §10.3)."""
    _drop_photo(db, part)
    mark_changed(db, [part.product_id])


def absorb(db, target: ProductPart, source: ProductPart) -> None:
    """Merge B into A: A keeps its own choice, B's photo goes after the commit (spec §10.3)."""
    _drop_photo(db, source)
    mark_changed(db, [target.product_id])


def forget_product(db, product_id: int) -> None:
    """The product is being deleted: its parts' photos go after the commit (plan E4, D8)."""
    unlink_after_commit(db, product_part_images_dir(product_id))
    mark_changed(db, [product_id])


def _copy_photos(pairs: list[tuple[Path, Path]], moving: bool) -> set[str]:
    """Copy each photo with its small copy (a thread). A pair that fails leaves nothing of itself; ``moving``
    – it is linked where it can be, and a failure is raised (``OSError``), unless the original is not there at
    all."""
    copied: set[str] = set()
    for source, target in pairs:
        written = [target, target.with_name(small_photo_name(target.name))]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not (moving and linked(source, written[0])):
                shutil.copyfile(source, written[0])
            small = source.with_name(small_photo_name(source.name))
            if small.is_file() and not (moving and linked(small, written[1])):
                shutil.copyfile(small, written[1])
        except OSError as exc:
            _unlink_all(written)
            logger.warning("Part photo %s was not copied: %s", source.name, type(exc).__name__)
            if moving and not isinstance(exc, FileNotFoundError):
                raise
            continue
        except BaseException:
            _unlink_all(written)
            raise
        copied.add(target.name)
    return copied


async def _copy_owned(db, pairs: list[tuple[Path, Path]], *, moving: bool = False) -> set[str]:
    """``_copy_photos`` for this transaction, owned to its end like ``_store_photo``: the copies
    are the transaction's, and a cancellation or an error removes every destination first."""
    destinations = [p for _source, target in pairs for p in (target, target.with_name(small_photo_name(target.name)))]
    for path in destinations:
        unlink_on_rollback(db, path)
    try:
        return await disk(_copy_photos, pairs, moving)
    except BaseException:
        await disk(_unlink_all, destinations)
        raise


async def copy_for_duplicate(db, pairs: list[tuple[ProductPart, ProductPart]], copy_product_id: int) -> None:
    """A duplicate's parts take their choices (spec §10.3). Call it AFTER the copy's links are made:
    a pin is copied only when its file really linked to the copy; otherwise the copy is explicitly
    auto -- the library's rights are not walked around through a picture. A photo copy that fails
    leaves nothing behind and the copy stays auto (consilium E4-R2)."""
    linked = set(
        (
            await db.execute(select(ProductPlate.library_file_id).where(ProductPlate.product_id == copy_product_id))
        ).scalars()
    )
    target = product_part_images_dir(copy_product_id)
    photos: list[tuple[ProductPart, Path, Path]] = []
    for source, copy in pairs:
        if source.image_source == "instance" and source.image_file_id in linked:
            copy.image_source = "instance"
            copy.image_file_id = source.image_file_id
            copy.image_plate_index = source.image_plate_index
            copy.image_identify_id = source.image_identify_id
        elif (path := _photo_path(source)) is not None:
            photos.append((copy, path, target / f"{uuid4().hex}{path.suffix}"))
    copied = await _copy_owned(db, [(src, dst) for _copy, src, dst in photos]) if photos else set()
    for copy, _src, dst in photos:
        if dst.name in copied:
            copy.image_source, copy.image_photo = "photo", dst.name
    mark_changed(db, [copy_product_id])


async def carry_photos(db, parts: Iterable[tuple[ProductPart, ProductPart]], source_id: int, target_id: int) -> None:
    """The picture choices of a product that becomes another one (spec workshop-product-merge). ``parts`` –
    each part with the one that has its picture now: itself, when it moved; the other product's, when they
    are one and that one had chosen none.

    A photo gets a new name; one whose file is gone gives way to the automatic pick, and one that is there
    and cannot be copied raises its ``OSError``: the old folder goes with the product
    (:func:`forget_product`). A pin stays: its file moved too."""
    source, target = product_part_images_dir(source_id), product_part_images_dir(target_id)
    photos = []
    for had, has in parts:
        if had.image_photo and PHOTO_NAME.fullmatch(had.image_photo):
            photos.append((has, source / had.image_photo, target / f"{uuid4().hex}{Path(had.image_photo).suffix}"))
        elif had.image_source == "instance":
            for name in ("image_source", "image_file_id", "image_plate_index", "image_identify_id"):
                setattr(has, name, getattr(had, name))
    copied = await _copy_owned(db, [(old, new) for _part, old, new in photos], moving=True) if photos else set()
    for part, _old, new in photos:
        has_it = new.name in copied
        part.image_source, part.image_photo = ("photo", new.name) if has_it else ("auto", None)
    mark_changed(db, [target_id])


def photo_for_export(part: ProductPart) -> tuple[str, Path] | None:
    path = _photo_path(part)
    return (part.image_photo, path) if path is not None else None


def manifest_entry(part: ProductPart, exported_photos: set[str]) -> dict:
    """The choice in ``product.json`` (spec §10.3). The pin names its file by library id here;
    ``product_card._write_export`` turns it into the file's hash, the only name an archive keeps
    unique (plan E4, D10)."""
    if part.image_source == "photo" and part.image_photo in exported_photos:
        return {"source": "photo", "photo": f"{PHOTO_MEMBER_ROOT}/{part.image_photo}"}
    if part.image_source == "instance" and part.image_file_id is not None:
        return {
            "source": "instance",
            "instance": {
                "library_file_id": part.image_file_id,
                "plate": part.image_plate_index,
                "identify_id": part.image_identify_id,
            },
        }
    return {"source": "auto"}


def exported_choice(entry: dict, hash_by_file: dict[int, str]) -> dict:
    """The manifest's image entry once the export knows its files' hashes (plan E4, D10): a pin names its
    file by the hash the export computed, the only name an archive keeps unique; a pin whose file was not
    exported travels as auto. Here and not in product_card, whose ``"source"`` keys are the attachments'."""
    if entry.get("source") != "instance":
        return entry
    instance = entry["instance"]
    digest = hash_by_file.get(instance["library_file_id"])
    if not digest:
        return {"source": "auto"}
    return {
        "source": "instance",
        "instance": {"file_hash": digest, "plate": instance["plate"], "identify_id": instance["identify_id"]},
    }


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _imported_pin(raw, file_by_hash: dict[str, int]) -> tuple[int, int, int] | None:
    """``(library_file_id, plate_index, identify_id)`` of an imported pin whose numbers fit the
    columns, or ``None`` (consilium E4-R3: ``plate = 2**100`` aborted the import at the flush)."""
    instance = raw if isinstance(raw, dict) else {}
    digest = instance.get("file_hash")
    file_id = file_by_hash.get(digest) if isinstance(digest, str) else None
    plate, identify_id = _whole(instance.get("plate")), _whole(instance.get("identify_id"))
    if file_id is None or plate is None or identify_id is None:
        return None
    if not (0 <= plate <= INT32_MAX and 0 <= identify_id <= ID_MAX):
        return None
    return file_id, plate, identify_id


async def import_choices(
    db,
    zf: zipfile.ZipFile,
    names: set[str],
    product_id: int,
    pairs: list[tuple[ProductPart, object]],
    file_by_hash: dict[str, int],
    *,
    prepared_photos=None,
) -> None:
    """The imported parts take their choices (spec §10.3; plan E4, D22). Call it after the links are made.

    A pin is kept only when it holds structurally on THIS farm: numbers in the columns' range, a
    plate the new product links, an object that resolves to this very part. Its pixels are not
    asked for -- on a new farm the plate renders later and the pin waits (``not_rendered``) --
    so ``set_choice``'s ready-only rule is deliberately not used here. Anything else, and a photo
    that is unreadable or refused, leaves the part on auto; a refused photo leaves no file (D21).
    """
    snap = None
    if any(isinstance(raw, dict) and raw.get("source") == "instance" for _part, raw in pairs):
        snap = await _load(db, [part.id for part, _raw in pairs])
    for part, raw in pairs:
        image = raw if isinstance(raw, dict) else {}
        if image.get("source") == "instance" and part.kind == "printed" and snap is not None:
            key = _imported_pin(image.get("instance"), file_by_hash)
            plate = snap.plates.get((product_id, key[0], key[1])) if key is not None else None
            if plate is None or plate.owners.get(key[2]) != part.id:
                continue
            part.image_source = "instance"
            part.image_file_id, part.image_plate_index, part.image_identify_id = key
        elif image.get("source") == "photo" and isinstance(image.get("photo"), str):
            member = posixpath.normpath(f"attachments/{image['photo']}")
            if not member.startswith(f"attachments/{PHOTO_MEMBER_ROOT}/") or member not in names:
                continue
            if zf.getinfo(member).file_size > attachment_limit():
                continue
            if prepared_photos is not None:
                prepared = prepared_photos.get(member)
                if prepared is None:
                    continue
                name, directory = prepared
                destination = product_part_images_dir(product_id)
                destination.mkdir(parents=True, exist_ok=True)
                for filename in (name, small_photo_name(name)):
                    target = (
                        destination / filename
                    )  # SEC-PATH-OK: generated encoded photo basename, never the ZIP member name
                    unlink_on_rollback(db, target)
                    # Already validated/encoded beside the final directory: publication is only rename.
                    await disk(
                        os.replace, directory / filename, target
                    )  # SEC-PATH-OK: same generated prepared basename
                part.image_source, part.image_photo = "photo", name
                continue
            try:
                content = await disk(zf.read, member)
                name = await _store_photo(db, product_id, content)
            except (_PhotoRefused, zipfile.BadZipFile, zlib.error, RuntimeError, OSError) as exc:
                logger.info("Imported part photo %s skipped: %s", posixpath.basename(member), type(exc).__name__)
                continue
            part.image_source, part.image_photo = "photo", name
    mark_changed(db, [product_id])


async def prepare_import_photos(zf, names, raw_parts, stage_id):
    """Inflate, validate and encode before the importer takes its account/domain writer."""
    prepared = {}
    directory = product_part_images_dir(stage_id)
    for raw in raw_parts:
        image = raw.get("image") if isinstance(raw, dict) else None
        if not isinstance(image, dict) or image.get("source") != "photo" or not isinstance(image.get("photo"), str):
            continue
        member = posixpath.normpath(f"attachments/{image['photo']}")
        if member in prepared or not member.startswith(f"attachments/{PHOTO_MEMBER_ROOT}/") or member not in names:
            continue
        if zf.getinfo(member).file_size > attachment_limit():
            continue
        try:
            content = await disk(zf.read, member)
            stem = uuid4().hex
            ext = await disk(_write_photo, content, directory, stem)
            prepared[member] = (f"{stem}.{ext}", directory)
        except (_PhotoRefused, zipfile.BadZipFile, zlib.error, RuntimeError, OSError):
            continue
    return prepared
