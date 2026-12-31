"""Pure helpers for normalising LibraryFile attributes.

Both ``detect_file_type`` and ``compute_file_tags`` exist so the seven
``LibraryFile()`` construction sites and the m035 / m036 migrations all
derive identical values from identical inputs. Any new detection rule
lands here, never inline in routes — that's how this codebase ended up
with three different ``.gcode.3mf`` interpretations in the first place
(naive split in upload, compound recognition in external scan,
hardcoded ``"gcode"`` in slicer-output).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import zipfile
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_SLICED_3MF_SUFFIX = ".gcode.3mf"

# The key ``compute_file_tags`` prefers over the filename when deciding whether
# a 3MF is sliced. Written by whoever parses the file; absent on rows that
# predate it, which the tag rule handles explicitly.
SLICED_GCODE_META_KEY = "has_sliced_gcode"


def sliced_gcode_members(names: Iterable[str]) -> list[str]:
    """The container members that are sliced G-code, in container order.

    THE rule, for every caller that already holds a ``namelist()`` — the
    library's classification, the archive's capabilities, plate list and G-code
    viewer, the virtual printer's ingest. Upstream #2993 is what several copies
    of it cost: the archive card showed a GCODE badge for a file the library,
    asking a different question, filed as a source project. A test fails on a
    second inline copy.
    """
    return [n for n in names if n.startswith("Metadata/") and n.endswith(".gcode")]


def names_carry_sliced_gcode(names: Iterable[str]) -> bool:
    """Do these container member names include sliced G-code?"""
    return bool(sliced_gcode_members(names))


def sliced_plates_in_3mf(path: str | Path) -> set[int] | None:
    """The numbers of the plates whose G-code this 3MF carries; ``None`` when it cannot be read."""
    try:
        with zipfile.ZipFile(str(path), "r") as zf:
            members = sliced_gcode_members(zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return None
    return {int(m.group(1)) for m in (re.fullmatch(r"Metadata/plate_(\d+)\.gcode", name) for name in members) if m}


def sliced_gcode_in_3mf(path: str | Path) -> bool | None:
    """Does this 3MF actually contain sliced G-code? ``None`` when unreadable.

    The one content check behind the ``gcode`` tag. A Bambu slicer writes
    ``Metadata/plate_N.gcode`` into the container; a project or model export
    does not, whatever it is called.

    ⚠️ Reads only the ZIP **central directory** — ``namelist()`` — and extracts
    nothing. That is what makes it cheap enough to run over a whole library in
    a migration, and it is the same read ``parse_plates_from_3mf`` already does
    to discover plates.

    ⚠️ ``None`` is not ``False``. A file that cannot be opened has not been
    shown to lack G-code, and the caller must fall back rather than record an
    answer it does not have.
    """
    try:
        with zipfile.ZipFile(str(path), "r") as zf:
            return names_carry_sliced_gcode(zf.namelist())
    except (OSError, zipfile.BadZipFile) as e:
        logger.debug("Could not inspect %s for sliced gcode: %s", path, e)
        return None


async def sliced_content_verdict(
    filename: str, path: str | Path | None, *, file_metadata: dict | None = None, may_have_changed: bool = False
) -> bool | None:
    """What a ``.3mf``'s CONTENT says about being sliced: yes, no, or unknown.

    The stored answer (``file_metadata["has_sliced_gcode"]``) is believed when
    there is one — it was written from these bytes. Only when none was ever
    recorded is the container opened, off the event loop, central directory
    only. ``None`` — not a ``.3mf`` at all (a raw ``.gcode`` has nothing to look
    inside), no path, or a file that could not be read — is NOT ``False``.

    ⚠️ ``may_have_changed`` — a file on a mounted share, whose stored answer is
    as old as the folder's last scan. A stored "no" is then confirmed by one
    fresh read before anybody is refused on it: the operator may have sliced the
    project and exported over the same name since. A file that cannot be read
    now keeps the stored answer. A stale "yes" needs no read here — the
    dispatcher reads the bytes it is about to send.
    """
    if not filename.lower().endswith(".3mf"):
        return None
    known = (file_metadata or {}).get(SLICED_GCODE_META_KEY)
    if known is not None:
        if may_have_changed and not known and path is not None:
            fresh = await asyncio.to_thread(sliced_gcode_in_3mf, path)
            if fresh is not None:
                return fresh
        return bool(known)
    if path is None:
        return None
    return await asyncio.to_thread(sliced_gcode_in_3mf, path)


async def sliced_by_content(filename: str, path: str | Path | None, *, file_metadata: dict | None = None) -> bool:
    """A ``.3mf`` that holds sliced G-code, whatever its name says (upstream #2993).

    A plate exported from the slicer or a print sent through the cloud reaches
    the library as ``Foo.3mf`` with its G-code intact; the file manager offers
    Print for it (the ``gcode`` tag follows the content since m137). An
    unreadable file is ``False`` here. The print gates do not call this — they
    ask ``sliced_source_refusal``, which also hears a known "no".
    """
    return await sliced_content_verdict(filename, path, file_metadata=file_metadata) is True


NOT_SLICED_DETAIL = "Not a sliced file. Only G-code, or a 3MF with sliced G-code inside, can be printed."
UNSLICED_PROJECT_DETAIL = (
    "This 3MF is named like a sliced file but holds no sliced G-code. Slice it first, then print the result."
)


async def sliced_source_refusal(
    filename: str,
    path: str | Path | None,
    *,
    file_metadata: dict | None = None,
    named: bool | None = None,
    may_have_changed: bool = False,
) -> str | None:
    """THE question every print gate asks of a source: why it cannot be printed, or ``None``.

    Content that is KNOWN decides, both ways: a sliced ``Foo.3mf`` passes
    (upstream #2993), and a project saved as ``Foo.gcode.3mf`` is refused
    (upstream #3435) — the slicer writes an unsliced project under any name, and
    the file manager already offers Slice for it, not Print. Content nobody could
    read (no recorded fact and a missing or unreadable file) is unknown, and the
    NAME rule decides as it always did; so does it for a raw ``.gcode``.

    ``named`` is the caller's own filename rule when it is narrower than
    ``utils.filename.is_sliced_file`` (the dispatcher's). ``may_have_changed``
    is said for a file on a mounted share — see ``sliced_content_verdict``.
    """
    verdict = await sliced_content_verdict(
        filename, path, file_metadata=file_metadata, may_have_changed=may_have_changed
    )
    if named is None:
        from backend.app.utils.filename import is_sliced_file

        named = is_sliced_file(filename)
    if verdict is True or (verdict is None and named):
        return None
    return UNSLICED_PROJECT_DETAIL if named else NOT_SLICED_DETAIL


async def archive_source_refusal(filename: str, path: str | Path | None) -> str | None:
    """The same question asked of an ARCHIVE's own file: refused only on content that is known.

    An archive never had a name rule — an external print is archived as
    ``Foo.3mf`` with its G-code inside, and a run from before the content gate
    may hold a project under a sliced name. So the name refuses nothing here:
    a container that opened and holds no sliced G-code is refused, and bytes
    nobody could read are sent as they always were. The name only picks the
    sentence. An archive row stores no sliced fact, so the container is read
    (central directory, off the loop).
    """
    refusal = await sliced_source_refusal(filename, path, named=True)
    if refusal is None:
        return None
    from backend.app.utils.filename import is_sliced_file

    return refusal if is_sliced_file(filename) else NOT_SLICED_DETAIL


def detect_file_type(filename: str) -> str:
    """Return the canonical ``library_files.file_type`` value for ``filename``.

    Single value, lower-cased, no compound representations:

    - ``foo.gcode.3mf`` → ``"gcode"``  (sliced 3MF zip with embedded G-code;
      same primary type as raw .gcode so the file-manager renders one
      "Print" affordance regardless of container shape)
    - ``foo.3mf``       → ``"3mf"``    (project / unsliced)
    - ``foo.gcode``     → ``"gcode"``  (raw G-code)
    - ``foo.stl``       → ``"stl"``
    - ``foo.step``      → ``"step"``
    - ``foo.stp``       → ``"stp"``
    - anything else     → ``"unknown"``

    The primary file_type stays singular for backward-compat (filter
    dropdown, FTS, Telegram bot). Composite identity ("this is a sliced
    3MF, not a raw .gcode") is exposed separately via
    :func:`compute_file_tags`.
    """
    lower = filename.lower()
    if lower.endswith(_SLICED_3MF_SUFFIX):
        return "gcode"
    ext = os.path.splitext(lower)[1]
    if not ext:
        return "unknown"
    return ext[1:]


def compute_file_tags(
    *,
    filename: str,
    file_type: str,
    file_metadata: dict | None,
    source_type: str | None,
    swap_compatible: bool,
) -> list[str]:
    """Composite tag list driving frontend badges + chip-row filter.

    Emission order here is grouped by semantics and is NOT the visual
    display order — the frontend's ``sortTagsForDisplay`` helper sorts
    by an explicit precedence list before rendering, so adjusting how
    the row reads is a one-file frontend change.

    Tag groups emitted:

    - **Format** chips (one per file extension; ``.gcode.3mf`` gets the
      composite ``gcode`` + ``3mf`` pair so the sliced container is
      visually distinct from a raw ``.gcode``; ``.stp`` collapses to
      the ``step`` chip).
    - **Readiness / state** chips, mutually exclusive in practice:
      ``sliced`` (BamDude sidecar output), ``project`` (unsliced
      ``.3mf`` package), ``geometry`` (raw mesh / CAD — STL / OBJ /
      STEP / STP).
    - **Structural modifiers**: ``multiplate``, ``swap``.
    - **Provenance**: ``makerworld``.

    Note: ``project`` is no longer a provenance tag — m037 retired the
    source-based ``project_*`` rule (near-empty hit rate) and re-purposed
    the name for the file-type semantic above. ``sliced`` is no longer
    grouped with provenance either (it answers the same "is it ready
    to print" question as ``project`` / ``geometry``).

    All inputs are taken explicitly so the m036/m037 backfill migrations
    can reuse the helper exactly as the runtime write paths do.
    """
    tags: list[str] = []
    lower_name = filename.lower()
    meta = file_metadata or {}

    # ⚠️ **Content beats the filename.** ``file_type`` comes from
    # ``detect_file_type(filename)``, so on its own the ``gcode`` tag answers
    # "is it NAMED like a sliced file", not "is it one" — and that tag is what
    # gates every "can this be printed" affordance. ``sliced_gcode_in_3mf``
    # looks inside the container; whoever parsed the file leaves the answer
    # here.
    #
    # ⚠️ Absent means unknown, NOT false. Three migrations (m036, m037, m041)
    # call this helper from stored metadata and never open a file, and rows
    # written before the key existed have no answer either. Both fall back to
    # the filename rule, which is what they were built on.
    # ⚠️ ``effective_type`` is resolved ONCE and drives both the format chip and
    # the readiness chip below. Deriving them separately is how a file could end
    # up tagged ``gcode`` and ``project`` at the same time — contradictory, and
    # invisible until something filtered on one of them.
    sliced_by_content = meta.get(SLICED_GCODE_META_KEY)
    effective_type = file_type
    if sliced_by_content is not None and file_type in ("gcode", "3mf"):
        # Only a 3MF container can be re-judged: the key is written by the 3MF
        # parse, and a raw ``.gcode`` never carries it.
        effective_type = "gcode" if sliced_by_content else "3mf"

    # Format chip(s).
    if effective_type == "gcode":
        tags.append("gcode")
        # Composite: a sliced 3MF carries both chips. Gated on the container
        # being a 3MF at all — a raw ``.gcode`` is sliced by definition and is
        # still not a 3MF, whatever the content key says.
        if lower_name.endswith(".3mf"):
            tags.append("3mf")
    elif effective_type == "3mf":
        tags.append("3mf")
    elif effective_type == "stl":
        tags.append("stl")
    elif effective_type == "obj":
        tags.append("obj")
    elif effective_type in ("step", "stp"):
        tags.append("step")
    # Anything else (txt, gif, image…) gets no format tag.

    # Readiness / state — mutually exclusive in practice. ``sliced``
    # wins over the file-type-derived ``project`` / ``geometry`` because
    # the source_type signal is more specific (a sliced .3mf is no
    # longer a project).
    if source_type in ("sliced", "archive"):
        # ⚠️ A file saved out of a print archive is sliced by definition — it was
        # printed. Without this it would fall through to no readiness tag at all,
        # because ``detect_file_type`` collapses ``.gcode.3mf`` to ``gcode`` and
        # the ``project`` branch below only catches a bare ``3mf``.
        tags.append("sliced")
    elif effective_type == "3mf":
        # ``detect_file_type`` already collapses sliced .gcode.3mf to
        # ``"gcode"``, so ``3mf`` here means the row is an unsliced project
        # package — by content where we know it, by name where we do not.
        tags.append("project")
    elif effective_type in ("stl", "obj", "step", "stp"):
        tags.append("geometry")

    # Structural modifiers.
    if meta.get("is_multi_plate") or len(meta.get("plates") or []) > 1:
        tags.append("multiplate")
    if swap_compatible:
        tags.append("swap")

    # Provenance.
    if source_type == "makerworld":
        tags.append("makerworld")

    return tags


def answered_file_tags(file) -> list[str]:
    """The row's system tags as an answer, with 'swap' exactly when the row's effective fact is True. A cache
    written before the hash rule may carry 'swap' for a row whose declaration is unknown (no valid hash,
    swap-source-lifecycle spec r4 §4), and one written before §8's classification lacks it for a legacy external
    row its share name declares (swap-source-declaration spec r3 §8, until m203's backfill persists it); the answer
    says what the next write of the cache will, and writes nothing."""
    from backend.app.services.swap_compatibility import library_fact

    tags = list(file.file_tags or [])
    effective = library_fact(file) is True
    if "swap" in tags and not effective:
        tags = [tag for tag in tags if tag != "swap"]
    elif effective and "swap" not in tags:
        # Where compute_file_tags puts it: after the structural chips, before provenance.
        at = tags.index("makerworld") if "makerworld" in tags else len(tags)
        tags.insert(at, "swap")
    return tags


async def sync_system_tags(db, file) -> list[str]:
    """Derive this file's system tags and write BOTH representations.

    The only writer of either. ``file_tags`` is the cache the hot path reads
    (the badge row, ``isSliced`` on the frontend, preview-tab visibility in
    ``routes/library.py``); the association rows in ``library_file_tags`` are
    what the catalog counts and the ``tag_ids`` filter queries. One function
    writing both at one moment is what makes keeping two representations safe —
    the moment there is a second writer they can disagree, and a file whose
    badges say "STL" while every filter says it does not exist is a bug nobody
    reports because nothing looks broken.

    Mostly an insert. The one re-derive today is the external-folder scan,
    when its answer to "does this 3MF hold G-code" changes (upstream #2993);
    renaming a file does not re-derive. It is written as a reconcile for that,
    for the m128 backfill, and because a re-derive path of its own would become
    a second definition of what a system tag means.

    Returns the codes, so a caller that needs them does not recompute.
    """
    from sqlalchemy import delete, select

    from backend.app.models.library import LibraryFileTag, LibraryTag
    from backend.app.services import drukarmy_files
    from backend.app.services.swap_compatibility import library_fact

    if file.id is None:
        # Writing the cache and silently skipping the rows is exactly the drift
        # this function exists to prevent, so fail rather than half-succeed.
        raise ValueError("sync_system_tags needs a flushed file – associations key off file.id")

    codes = compute_file_tags(
        filename=file.filename,
        file_type=file.file_type,
        file_metadata=file.file_metadata,
        source_type=file.source_type,
        # The declaration as the reader answers it: without a valid hash it is unknown, and no tag promises it.
        swap_compatible=library_fact(file) is True,
    )
    # Not of the file itself, hence not in ``compute_file_tags``: DrukArmy took it off, and this copy stayed.
    if await drukarmy_files.withdrawn(db, file.id):
        codes.append(drukarmy_files.WITHDRAWN)
    file.file_tags = codes

    wanted = dict(
        (await db.execute(select(LibraryTag.code, LibraryTag.id).where(LibraryTag.is_system.is_(True)))).all()
    )
    wanted_ids = {wanted[code] for code in codes if code in wanted}

    current_ids = set(
        (
            await db.execute(
                select(LibraryFileTag.tag_id)
                .join(LibraryTag, LibraryTag.id == LibraryFileTag.tag_id)
                .where(LibraryFileTag.file_id == file.id, LibraryTag.is_system.is_(True))
            )
        )
        .scalars()
        .all()
    )

    stale = current_ids - wanted_ids
    if stale:
        # Scoped to this file AND to the ids we resolved as system — a broader
        # delete would strip the labels the user applied by hand.
        await db.execute(
            delete(LibraryFileTag).where(LibraryFileTag.file_id == file.id, LibraryFileTag.tag_id.in_(stale))
        )
    missing = wanted_ids - current_ids
    if missing:
        await db.execute(LibraryFileTag.__table__.insert(), [{"file_id": file.id, "tag_id": tid} for tid in missing])

    return codes


def skip_objects_supported_from_metadata(file_metadata: dict | None) -> bool:
    """Whether per-object skipping will work for a file, from stored metadata.

    Mirrors ``services.archive.extract_skip_support_from_3mf`` — which reads the
    same two fields live from the 3MF — so the list badge and the preview banner
    can never contradict each other. Agreement is by construction, not by
    coincidence: ``ThreeMFParser._extract_print_settings`` has already applied
    the "absent ``gcode_label_objects`` means True" Bambu Studio default before
    writing the key, and already omits ``exclude_object`` entirely when the 3MF
    carries no interpretable value. A missing key therefore reads as False here,
    which is the honest answer — without ``exclude_object`` the slicer emits no
    ``M624``/``M625`` and the printer physically cannot exclude anything,
    whatever the object list says.

    Lives beside :func:`compute_file_tags` for the same reason it does: every
    ``LibraryFile()`` construction site and the m114 backfill must derive an
    identical value from identical inputs.
    """
    meta = file_metadata or {}
    return bool(meta.get("gcode_label_objects")) and bool(meta.get("exclude_object"))


def folder_activity_at(folder, latest_file_activity: datetime | None = None) -> datetime:
    """When a folder was last meaningfully touched — the folder-sort key (#1770, #2680).

    Two sources, newest wins: the folder's own timestamp and the newest activity
    among the files it contains. The folder's own timestamp prefers the real
    on-disk mtime (``fs_modified_at``, written by the external scan) and falls
    back to ``updated_at``, which is all we have for internal folders and for
    external ones not yet re-scanned since m129.

    Lives here rather than inline for the reason the rest of this module does:
    seven routes in ``routes/library.py`` answered this question with seven
    copies of the same expression, and adding the on-disk source to six of them
    would have been the kind of half-fix this cycle has already paid for twice.

    Takes ``latest_file_activity`` rather than querying: the callers differ in
    how they get it (one grouped aggregate for the whole tree, a scalar
    aggregate for a single folder, and nothing at all for a folder that was
    just created), and passing it in is what lets all three share the rule.
    """
    own = folder.fs_modified_at or folder.updated_at
    if latest_file_activity is None:
        return own
    return max(own, latest_file_activity)
