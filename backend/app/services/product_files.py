"""Filesystem locations and typed-attachment rules owned by products.

A product's attachments are ONE JSON list on the row (``Product.attachments``)
with the files under ``<archive_dir>/products/<id>/attachments/`` — m158's
layout, and the entry shape it already wrote for the project templates it
converted (``category, filename, original_name, size, sort_order, source,
uploaded_at``).

⚠️ **The per-category allowlists below are the only thing standing between the
upload route and an executable landing in that directory** (spec §Risks). Widen
a row for a named reason; there is deliberately no "any extension" fallback and
no way to reach the writer without passing one of them.
"""

import asyncio
import logging
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from backend.app.core.config import settings
from backend.app.models.product import Product
from backend.app.services import product_gate
from backend.app.services.preview_artifacts import disk

logger = logging.getLogger(__name__)

# The upload allowlists live HERE, in the service, and both the project routes
# and the product routes read them from here. They started out in
# ``routes/projects.py``; a service importing a route module was the wrong way
# round and made ``routes/projects.py`` unable to import this module back.
# Duplicating them instead was never an option: ``other`` IS the project
# attachments' allowlist and the picture set IS the project cover set (both
# answer "will a browser render this in an <img>"), so two copies would drift,
# and the drift would be silent.
ALLOWED_ATTACHMENT_EXTENSIONS = {
    # Images
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".bmp",
    ".ico",
    # Documents
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".odt",
    ".ods",
    ".odp",
    ".txt",
    ".rtf",
    ".csv",
    ".md",
    # 3D/CAD files
    ".stl",
    ".obj",
    ".3mf",
    ".step",
    ".stp",
    ".iges",
    ".igs",
    ".f3d",
    ".scad",
    # Archives
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    # Code/scripts (for Klipper macros, scripts, etc.)
    ".py",
    ".sh",
    ".cfg",
    ".conf",
    ".gcode",
    ".ini",
    # Other common formats
    ".json",
    ".xml",
    ".yaml",
    ".yml",
}

# Cover / picture uploads accept only common web-renderable image types.
# Subset of ALLOWED_ATTACHMENT_EXTENSIONS minus .svg/.ico because those don't
# render well as a card thumbnail (#1155).
COVER_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
IMAGE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

# One attachment's ceiling. Every path that moves these bytes — the upload
# route, the 3MF import, the card-file/card-download readers — buffers the WHOLE
# file in memory, so the cap is a memory bound before it is a policy: without it
# a 2 GB member inside a 3MF is a 2 GB allocation on a Raspberry Pi. 50 MB
# comfortably clears a photo, a slicer PDF and a spreadsheet.
MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024

# A product export's ceiling — a different question from an attachment's, and a
# much larger answer: the archive carries every 3MF the product prints from, and
# a plated multi-material 3MF is routinely hundreds of megabytes. This is a
# TRANSPORT bound, not a policy — "what a farm will accept back in one request".
#
# The import route checks it twice: against the declared ``Content-Length``, a
# cheap refusal before any of our work but only the client's word; and then
# against the real size of the part FastAPI has ALREADY spooled to a
# ``SpooledTemporaryFile`` before the handler ran. Nothing is streamed here and
# nothing is buffered by us — by the time anything can refuse, the bytes are
# already on the server's disk. Bounding the ALLOCATION is a separate number,
# :data:`MAX_IMPORT_MEMBER_BYTES` below.
MAX_IMPORT_BYTES = 2 * 1024**3

# One MEMBER of that archive, and a much smaller number than the archive itself.
# The import's per-file ceiling: a member is inflated into a staging file and
# handed to ``store_library_upload`` from disk, never held whole in memory
# (2026-12-02), so this is no longer a memory bound — it stays the size a
# product card's file may have. 200 MB clears a plated multi-material 3MF with
# room to spare.
MAX_IMPORT_MEMBER_BYTES = 200 * 1024 * 1024

# The MANIFEST's own ceiling, and it is neither of the two above.
# ⚠️ ``product.json`` is the one member ``import_zip`` inflates and parses ON THE
# EVENT LOOP — everything else goes through ``to_thread`` — because it has to be
# read before the coroutine knows whether the archive is worth threading for.
# That makes it the cheapest deflate bomb in the product: a few kilobytes on the
# wire that inflate to gigabytes inside a request that has already passed the
# transport gate. The check is against the ZIP's DECLARED uncompressed size, so
# it refuses the bomb instead of reporting it afterwards. 2 MB is orders of
# magnitude above a real manifest (a product with a hundred parts and a hundred
# files is tens of kilobytes) and small enough that parsing it on the loop is
# not a stall.
MAX_IMPORT_MANIFEST_BYTES = 2 * 1024 * 1024


def attachment_limit() -> int:
    """The ceiling, read at call time.

    ⚠️ Every caller asks through this and :func:`exceeds_attachment_limit`, never
    by importing the constant: a module that binds the name at import time keeps
    the value it saw, so the number a 413 REPORTS would drift from the number the
    gate ENFORCED the moment anything changed it. (That is also what lets a test
    lower the cap instead of building a 50 MB fixture — and the first version of
    this code shipped exactly that drift, caught by such a test.)
    """
    return MAX_ATTACHMENT_BYTES


def exceeds_attachment_limit(size: int | None) -> bool:
    """``True`` when a member is too big to move."""
    return size is not None and size > attachment_limit()


def import_limit() -> int:
    """The product-import ceiling, read at call time.

    Same rule as :func:`attachment_limit`, for the same reason: a module that
    binds the name at import time keeps the value it saw, so the number a 413
    REPORTS would drift from the number the gate ENFORCED. It is also what lets
    a test lower the ceiling instead of producing two gigabytes.
    """
    return MAX_IMPORT_BYTES


def import_member_limit() -> int:
    """The per-member ceiling of an import, read at call time. Same rule again."""
    return MAX_IMPORT_MEMBER_BYTES


def import_manifest_limit() -> int:
    """The ceiling on ``product.json`` alone, read at call time. Same rule again."""
    return MAX_IMPORT_MANIFEST_BYTES


# Order matters: it is the order the product page renders the sections in, and
# therefore the order ``GET /attachments`` answers in.
ATTACHMENT_CATEGORIES = ("pictures", "bom_docs", "assembly", "other")

# Where an attachment entry came from. A CLOSED set of three, and the frontend
# switches on it — so the constants live here and every writer uses them rather
# than spelling a string of its own. The three writers are the upload route
# (``manual``), ``product_card.fill_from_file`` (``3mf``) and
# ``product_card.import_zip`` (``import``); m158's converted project attachments
# were written as ``manual`` by a migration that is frozen and cannot import
# these.
#
# ⚠️ The wire type stays a plain ``str`` (``ProductAttachmentOut.source``), NOT a
# Literal. A hand-edited JSON column or a restored backup carrying something else
# must render the product page, not 500 it — the same tolerance ``size`` and
# ``uploaded_at`` are given two lines below it.
SOURCE_MANUAL = "manual"
SOURCE_3MF = "3mf"
SOURCE_IMPORT = "import"
SOURCE_VALUES = (SOURCE_MANUAL, SOURCE_3MF, SOURCE_IMPORT)

CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "pictures": set(COVER_EXTENSIONS),
    "bom_docs": {".xls", ".xlsx", ".pdf", ".csv"},
    # An assembly guide is a document or a set of steps shown as images.
    "assembly": {".pdf", ".md"} | COVER_EXTENSIONS,
    "other": set(ALLOWED_ATTACHMENT_EXTENSIONS),
}


def product_attachments_dir(product_id: int) -> Path:
    """``<DATA_DIR>/products/<id>/attachments`` — the product-side twin of
    ``routes/projects.py::get_project_attachments_dir``; its own root since m177."""
    return Path(settings.products_dir) / str(product_id) / "attachments"


def product_part_images_dir(product_id: int) -> Path:
    """``<DATA_DIR>/products/<id>/part-images`` — the parts' photos and their small copies
    (spec part-thumbnails §8.6), under the product root the backup already carries. Only
    ``services/part_images.py`` writes here."""
    return Path(settings.products_dir) / str(product_id) / "part-images"


def safe_attachment_name(filename: str) -> str:
    """The projects routes' literal path-traversal guard, in one place.

    Over the wire ``{filename}`` is a plain path parameter, so a name carrying a
    separator never reaches a handler at all — Starlette 404s it in the router.
    This is defence in depth for a future ``:path`` converter or a second
    caller, and it runs BEFORE the path join, always.
    """
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    return filename


def image_media_type(filename: str) -> str:
    return IMAGE_CONTENT_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")


def _rows(product: Any) -> list[dict]:
    """Every well-formed entry of the JSON column. A row without a filename
    names no file and is skipped rather than crashing the product page."""
    return [a for a in (product.attachments or []) if isinstance(a, dict) and a.get("filename")]


def sorted_attachments(product: Any) -> list[dict]:
    """Category order first, then the gallery's own ``sort_order``."""
    rank = {category: i for i, category in enumerate(ATTACHMENT_CATEGORIES)}
    return sorted(
        (dict(a) for a in _rows(product)),
        key=lambda a: (rank.get(a.get("category"), len(rank)), a.get("sort_order") or 0, a.get("filename")),
    )


def category_entries(product: Any, category: str) -> list[dict]:
    """One category's entries in gallery order."""
    return [a for a in sorted_attachments(product) if a.get("category") == category]


def attachment_entry(product: Any, filename: str) -> dict | None:
    return next((dict(a) for a in _rows(product) if a.get("filename") == filename), None)


def effective_cover(product: Any) -> str | None:
    """The cover rule (spec §Decisions 4): the explicit column when set, else
    the first ``pictures`` attachment by ``sort_order``, else nothing.

    Deliberately does NOT touch the filesystem — it runs once per row in two
    list endpoints. A column pointing at a vanished file is healed by the route
    that tried to serve it.
    """
    if product.cover_image_filename:
        return product.cover_image_filename
    pictures = category_entries(product, "pictures")
    return pictures[0]["filename"] if pictures else None


async def as_it_is_now(db: Any, product_id: int) -> Product | None:
    """The product behind its gate, read again; None – it is gone. ``attachments`` and the cover are written
    whole, so every writer of them asks here first: another upload, or a product that was merged into this
    one, may have changed them since it was read (spec workshop-product-merge). Files are written before."""
    await product_gate.product_gate(db, [product_id])
    return await db.get(Product, product_id, populate_existing=True)


async def add_attachment(
    db: Any, product_id: int, category: str, name: str, content: bytes, source: str
) -> dict | None:
    """Write a file under the product and list it last in its category; None – the product is gone. The
    caller has asked :data:`CATEGORY_EXTENSIONS` and the size, and commits: the file is the transaction's,
    and goes with one that does not land.
    ``OSError`` – it could not be written."""
    from backend.app.services import part_images  # it reads this module's folders

    directory = product_attachments_dir(product_id)
    directory.mkdir(parents=True, exist_ok=True)
    stored = f"{uuid.uuid4().hex}{Path(name).suffix.lower()}"
    path = directory / stored  # SEC-PATH-OK: uuid4().hex + an extension the caller found in the category's allowlist
    # Off the loop: an attachment is up to 50 MB and a write to a NAS-backed
    # archive directory blocks for as long as that mount feels like.
    part_images.unlink_on_rollback(db, path)
    await asyncio.to_thread(path.write_bytes, content)
    if (product := await as_it_is_now(db, product_id)) is None:
        return None
    entry = {
        "category": category,
        "filename": stored,
        "original_name": name,
        "size": len(content),
        "sort_order": next_sort_order(product, category),
        "source": source,
        # UTC and aware — see the same stamp in ``product_card``.
        "uploaded_at": datetime.now(UTC).isoformat(),
    }
    product.attachments = [*(product.attachments or []), entry]
    return entry


async def missing_files(product: Any) -> set[str]:
    """The stored names of its attachments and its cover that are not on the disk."""
    directory = product_attachments_dir(product.id)
    listed = {*(entry["filename"] for entry in _rows(product)), product.cover_image_filename} - {None, ""}
    if not listed:
        return listed
    return listed - await disk(lambda: {path.name for path in directory.iterdir()} if directory.is_dir() else set())


def linked(source: Path, target: Path) -> bool:
    """The file under a second name, for one whose first name goes when the transaction lands: a merge needs
    no room on the disk for what it moves. False – it has to be copied: not every file system has links."""
    try:
        os.link(source, target)
    except OSError as e:
        logger.debug("%s cannot be linked: %s", source.name, e)
        return False
    return True


def _copy_attachments(pairs: list[tuple[Path, Path]], moving: bool) -> set[str]:
    """Copy each file (a thread) and name the copies that were made. One that fails leaves nothing of itself;
    ``moving`` – it is linked where it can be, and a failure is raised (``OSError``), unless the original is not
    there at all."""
    made: set[str] = set()
    for source, target in pairs:
        if not source.is_file():
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not (moving and linked(source, target)):
                shutil.copy2(source, target)
        except OSError as e:
            target.unlink(missing_ok=True)
            logger.warning("Product attachment %s could not be copied: %s", source.name, e)
            if moving and not isinstance(e, FileNotFoundError):
                raise
            continue
        made.add(target.name)
    return made


async def carry_attachments(
    db: Any, source_id: int, target_id: int, entries: list[dict], cover: str | None, *, moving: bool = False
) -> tuple[list[dict], str | None]:
    """Copy one product's attachment files to another and return the new rows and the new cover's name.

    ⚠️ **Fresh stored names, not a directory copy**: two products' galleries never name the same file, which
    is what would let deleting one take the other's pictures with it. The ``original_name`` stays.

    ⚠️ **The dedicated cover is not a gallery entry**, so it is copied by itself, under its own prefix: the
    routes know it by that. A cover that IS a gallery picture becomes that picture's new name.

    A file whose bytes are gone is dropped rather than carried as a row that resolves to nothing. The copies
    are the transaction's: they go again if it does not land.

    ``moving`` – the originals go when it does land, so a file that is there and cannot be copied ends it
    with its ``OSError``. A duplicate goes on without it: the original stays.
    """
    from backend.app.services import part_images  # it reads this module's folders

    source, target = product_attachments_dir(source_id), product_attachments_dir(target_id)

    def fresh(stored: Any, prefix: str = "") -> tuple[Path, Path] | None:
        try:
            safe_attachment_name(stored)
        except (HTTPException, TypeError):  # a hand-edited row; its file is not ours to guess at
            return None
        name = f"{prefix}{uuid.uuid4().hex}{Path(stored).suffix.lower()}"
        return source / stored, target / name  # SEC-PATH-OK: guarded just above; uuid4().hex + the file's extension

    pairs = [(entry, pair) for entry in entries if (pair := fresh(entry.get("filename"))) is not None]
    own = fresh(cover, "cover_") if cover and cover not in {old.name for _, (old, _) in pairs} else None
    wanted = [pair for _, pair in pairs] + ([own] if own else [])
    for _, new in wanted:
        part_images.unlink_on_rollback(db, new)
    made = await disk(_copy_attachments, wanted, moving) if wanted else set()

    stamp = datetime.now(UTC).isoformat()
    rows = [{**entry, "filename": new.name, "uploaded_at": stamp} for entry, (_, new) in pairs if new.name in made]
    names = {old.name: new.name for old, new in wanted if new.name in made}
    return rows, names.get(cover) if cover else None


async def forget_attachments(db: Any, product_id: int) -> None:
    """The product's attachments leave the disk once this transaction lands. File by file and by the names
    there are now: SQLite may give the number to a new product, whose own files are none of these."""
    from backend.app.services import part_images  # it reads this module's folders

    directory = product_attachments_dir(product_id)
    for path in await disk(lambda: list(directory.iterdir()) if directory.is_dir() else []):
        part_images.unlink_after_commit(db, path)
    part_images.unlink_after_commit(db, directory)


def next_sort_order(product: Any, category: str) -> int:
    """Append position within a category — the orders are per category, so two
    categories both start at 0."""
    orders = [a.get("sort_order") or 0 for a in _rows(product) if a.get("category") == category]
    return max(orders) + 1 if orders else 0
