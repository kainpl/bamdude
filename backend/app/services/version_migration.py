"""Moving pending work to a library file's new version (spec library-file-new-version r3, §4).

The wizard's preview, computed and written nowhere: every waiting job of the file, read against the snapshot it
holds, and what the move would make of it — its plate followed through the version's pairs (or the content
pairing when the bytes are older, or another file replaces this one), its file-derived facts recomputed from the
new slice. A job the new plate does not fit — a pinned layout or rack pick that no longer lands, an unknown swap
fact on a swap printer, a printer the slice is not for, a plate without a pair or without G-code — waits for the
operator's decision, and staying is the default. Printing, archive, foreign and copy-less jobs are shown and never
touched.

An order line's need is what it still lacks once every job that STAYS is counted by its own bytes
(``plan_engine.queued_yield_by_line`` → ``recipes_for_job``). The jobs that move cover it 1:1 on the new plate;
what they leave is covered by the new version's plates only (``plan_engine.cover``) and added to the AutoQueue;
what they over-cover is removed — the AutoQueue before a printer's queue, a queue's tail before its head.

The preview's ``revision`` is the digest of what it was computed from — every listed row's basis, the file's
identity (and the replacement's), the line rows and the restore epoch. It is no signature: the apply computes the
preview again under its locks and refuses when the revision differs.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.product import Product
from backend.app.models.project_line import ProjectLine
from backend.app.models.queue_source import QueueSource
from backend.app.services import queue_sources
from backend.app.services.library_version_pairing import pair_plates, plate_sets
from backend.app.services.library_versions import plate_sliced, plate_summary
from backend.app.services.order_queue import awaiting_auto_row_conditions

#: The most queue rows one apply moves (spec §4, plan decision): more is refused; those jobs keep their own bytes.
MAX_ROWS = 500

KEEP_OR_CANCEL = ["keep", "cancel"]
KEEP_MOVE_OR_CANCEL = ["keep", "move", "cancel"]
KEEP_AUTO_OR_CANCEL = ["keep", "to_auto", "cancel"]

Table = Literal["print_queue", "auto_queue"]
Action = Literal["move", "decide", "untouched", "remove"]


class VersionMigrationTooLarge(Exception):
    """More waiting rows than one apply moves."""

    def __init__(self, count: int):
        super().__init__(f"{count} queue rows exceed the limit of {MAX_ROWS}")
        self.count = count


@dataclass
class JobMove:
    """One queue row and what the move does to it."""

    table: Table
    id: int
    action: Action
    #: decide / untouched / remove: overrides_do_not_fit | rack_choice | swap_unknown | model_mismatch |
    #: plate_unpaired | plate_unsliced | printing | archive_source | not_in_scope | no_own_copy | line_covered
    reason: str | None
    old_plate: int
    new_plate: int | None
    recomputed: dict[str, Any] = field(default_factory=dict)
    #: For ``decide``: the actions the operator may choose, the first being the default.
    options: list[str] = field(default_factory=list)
    line_id: int | None = None
    printer_id: int | None = None
    #: The printer queue (the lane) a printer row stands in.
    queue_id: int | None = None
    position: int = 0
    #: The new plate takes the job's slots as they were (``{slot: type}``): its pins and rack pick still land.
    fits: bool = False
    #: ``False`` — «output not checked»: the job's bytes are not described yet, or are older than the previous
    #: version (no recorded plate pairs), so its plate was paired by content alone (spec §3, Review Focus 4).
    checked: bool = True
    #: The job's parts against its own snapshot: ``{key, name, old, new, kind}`` (``library_versions.part_rows``).
    parts: list[dict] = field(default_factory=list)


@dataclass
class LineMove:
    """One order line's work on the new version."""

    line_id: int
    #: Units the line still lacks once the work that stays is counted by its own bytes.
    need: int
    keep_ids: list[tuple[str, int]]
    #: ``{"product_plate_id", "plate_index", "quantity"}`` — new AutoQueue prints.
    add: list[dict]
    #: Moving jobs the line no longer needs: the AutoQueue before a printer's queue, the tail before the head.
    remove: list[tuple[str, int]]


@dataclass
class MigrationPreview:
    revision: str
    file_id: int
    replacement_id: int | None
    plates: list[dict]
    jobs: list[JobMove]
    lines: list[LineMove]
    held_printers: list[int]


def _plates_of(meta: Mapping | None) -> list[int]:
    indices = sorted(
        {plate["index"] for plate in (meta or {}).get("plates") or [] if isinstance(plate, dict) and "index" in plate}
    )
    return indices


def _slots(meta: Mapping | None, index: int) -> dict[int, str] | None:
    """``slot_id → filament type`` of one plate, as the slice describes it; ``None`` when it does not."""
    if meta is None:
        return None
    slots: dict[int, str] = {}
    for filament in plate_summary(dict(meta), index)["filaments"]:
        slot = filament.get("slot_id")
        if type(slot) is int:
            slots[slot] = str(filament.get("type") or "")
    return slots


def _nozzle(meta: Mapping | None) -> str | None:
    value = (meta or {}).get("nozzle_diameter")
    return None if value is None else str(value)


def _model(meta: Mapping | None) -> str | None:
    from backend.app.utils.printer_models import normalize_model_name

    raw = (meta or {}).get("sliced_for_model")
    return normalize_model_name(raw) if isinstance(raw, str) else None


def _decode(value) -> Any:
    if value is None or not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


class _Pairing:
    """Which new plate an old one became: the version's own pairs for its previous bytes, else the content."""

    def __init__(self, target_meta: Mapping | None, previous: LibraryFileVersion | None, *, use_previous: bool):
        self.target_meta = target_meta
        self.target_sets = plate_sets(dict(target_meta or {}))
        self.previous = previous if use_previous else None
        self._by_meta: dict[str, dict[int, int]] = {}

    def new_plate(self, sha256: str, old_meta: Mapping | None, old_plate: int) -> int | None:
        # Pairs are filed by ``plate_sets`` keys, where a single-plate file's plate is ``0``; a job names
        # the plate by its index in the file, or none. Ask in the key and answer in the target's own index.
        single = old_meta is not None and set(plate_sets(dict(old_meta))) == {0}
        if old_plate == 0 and not single:
            return 0 if len(self.target_sets) <= 1 else None
        old_key = 0 if single else old_plate
        new_key: int | None = None
        previous = self.previous
        if previous is not None and previous.file_hash == sha256:
            from backend.app.services.plan_engine import _int_pairs

            pairs = _int_pairs(previous.plate_pairs)
            new_key = pairs.get(old_key, pairs.get(old_plate))
        if new_key is None and old_meta is not None:
            key = json.dumps(old_meta, sort_keys=True, default=str)
            if key not in self._by_meta:
                self._by_meta[key] = pair_plates(plate_sets(dict(old_meta)), self.target_sets).pairs
            new_key = self._by_meta[key].get(old_key)
        if new_key == 0:
            return _sole_plate_index(self.target_meta)
        return new_key


def _parts_against(old_meta: Mapping, old_plate: int, new_meta: Mapping, new_plate: int) -> list[dict]:
    """What the job printed on its plate against what the new plate prints (by object name and count)."""
    from backend.app.services.library_versions import part_rows
    from backend.app.services.product_composition import plate_key_counts

    old_counts, old_names = plate_key_counts(dict(old_meta), old_plate)
    new_counts, new_names = plate_key_counts(dict(new_meta), new_plate)
    return part_rows(old_counts, new_counts, {**new_names, **old_names})


def _sole_plate_index(meta: Mapping | None) -> int:
    """The index a single-plate file's one plate carries in the file (``1`` when the file does not say)."""
    for plate in (meta or {}).get("plates") or []:
        if isinstance(plate, dict) and isinstance(plate.get("index"), int) and plate["index"] > 0:
            return plate["index"]
    return 1


async def _rows(db: AsyncSession, file_id: int) -> tuple[list[tuple[PrintQueueItem, int | None]], list[AutoQueueItem]]:
    printer_rows = (
        await db.execute(
            select(PrintQueueItem, PrinterQueue.printer_id)
            .outerjoin(PrinterQueue, PrinterQueue.id == PrintQueueItem.queue_id)
            .where(PrintQueueItem.library_file_id == file_id, PrintQueueItem.status.in_(("pending", "printing")))
            .order_by(PrintQueueItem.id)
        )
    ).all()
    auto_rows = (
        (
            await db.execute(
                select(AutoQueueItem)
                .where(AutoQueueItem.library_file_id == file_id, *awaiting_auto_row_conditions())
                .order_by(AutoQueueItem.id)
            )
        )
        .scalars()
        .all()
    )
    return [(row, printer_id) for row, printer_id in printer_rows], list(auto_rows)


def _recomputed_printer(row: PrintQueueItem, new_plate: int, target_meta, fits: bool) -> dict:
    summary = plate_summary(dict(target_meta or {}), new_plate)
    return {
        "plate_id": new_plate or None,
        "print_time_seconds": summary["time_seconds"],
        "filament_slots": _slots(target_meta, new_plate) or {},
        "file_model": _model(target_meta),
        # A layout that still lands keeps the operator's mapping; any other is planned again at dispatch.
        "ams_mapping": row.ams_mapping if fits else None,
        "nozzle_mapping": row.nozzle_mapping if fits else None,
        "nozzle_rack_choice": row.nozzle_rack_choice if fits else None,
    }


def _recomputed_auto(row: AutoQueueItem, new_plate: int, old_meta, target_meta) -> dict:
    from backend.app.utils.printer_models import normalize_model_name

    slots = _slots(target_meta, new_plate) or {}
    new_model = _model(target_meta)
    # A target the file chose follows the file; one the operator chose stays while the new slice still fits it.
    target = normalize_model_name(row.target_model) if row.target_model else None
    if target is None or target == _model(old_meta) or new_model is None:
        target = new_model or target
    else:
        from backend.app.utils.model_compatibility import model_compatibility

        if model_compatibility(new_model, target) == "incompatible":
            target = new_model
    return {
        "plate_id": new_plate or None,
        "required_filament_types": list(dict.fromkeys(slots[slot] for slot in sorted(slots))),
        "print_time_seconds": plate_summary(dict(target_meta or {}), new_plate)["time_seconds"],
        "target_model": target,
        "filament_slots": slots,
        "slicer_options": row.slicer_options,
    }


def _printer_pins(row: PrintQueueItem) -> tuple[bool, bool]:
    """(a pinned layout or forced colours, a rack pick / BambuStudio nozzle mapping) — what a changed slot set
    can no longer carry."""
    from backend.app.services.filament_policy import queue_policy

    policy = queue_policy(row)
    pinned = policy.mode == "pinned" or bool(policy.filament_overrides)
    rack = bool(_decode(row.nozzle_rack_choice)) or bool(_decode(row.nozzle_mapping))
    return pinned, rack


async def preview(
    db: AsyncSession,
    *,
    library_file_id: int,
    replacement_file_id: int | None,
    actor_id: int | None = None,
    can_update_all: bool = True,
    scope: frozenset[int] | None = None,
    decide: Mapping[str, str] | None = None,
) -> MigrationPreview:
    """What moving ``library_file_id``'s waiting work to its current bytes — or to ``replacement_file_id``'s —
    would do. Reads only. ``decide`` (``"table:id" → keep | move | to_auto | cancel``) is the operator's answer
    for the rows that wait for one; the lines are computed with it (absent = the default, keep)."""
    from backend.app.core.printer_scope import allows
    from backend.app.services.library_versions import identity_token
    from backend.app.services.print_state_recovery_preview import digest
    from backend.app.services.queue_row_basis import row_basis
    from backend.app.services.queue_sources import current_epoch
    from backend.app.services.swap_compatibility import confirm, library_source
    from backend.app.utils.model_compatibility import model_compatibility

    file = await db.get(LibraryFile, library_file_id, populate_existing=True)
    if file is None:
        raise LookupError(library_file_id)
    target = file
    if replacement_file_id is not None:
        target = await db.get(LibraryFile, replacement_file_id, populate_existing=True)
        if target is None:
            raise LookupError(replacement_file_id)
    option_two = target.id != file.id
    target_meta = target.file_metadata if isinstance(target.file_metadata, dict) else {}
    previous = await db.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == file.id))
    pairing = _Pairing(target_meta, previous, use_previous=not option_two)

    printer_rows, auto_rows = await _rows(db, file.id)
    source_ids = {row.queue_source_id for row, _ in printer_rows} | {row.queue_source_id for row in auto_rows}
    source_ids.discard(None)
    sources: dict[int, tuple[str, dict | None]] = {}
    if source_ids:
        for source_id, sha256, plate_meta in (
            await db.execute(
                select(QueueSource.id, QueueSource.sha256, QueueSource.plate_metadata).where(
                    QueueSource.id.in_(sorted(source_ids))
                )
            )
        ).all():
            sources[source_id] = (sha256, plate_meta if isinstance(plate_meta, dict) else None)

    def current(row) -> bool:
        source = sources.get(row.queue_source_id)
        return not option_two and source is not None and source[0] == file.file_hash

    printer_rows = [(row, printer_id) for row, printer_id in printer_rows if not current(row)]
    auto_rows = [row for row in auto_rows if not current(row)]
    if len(printer_rows) + len(auto_rows) > MAX_ROWS:
        raise VersionMigrationTooLarge(len(printer_rows) + len(auto_rows))

    printer_ids = sorted({printer_id for _, printer_id in printer_rows if printer_id is not None})
    printers = {
        printer.id: printer
        for printer in (await db.execute(select(Printer).where(Printer.id.in_(printer_ids)))).scalars()
    }
    swap_fact = confirm(*library_source(target), target.file_hash)
    new_model, new_nozzle = _model(target_meta), _nozzle(target_meta)

    def old_meta_of(row) -> tuple[str | None, Mapping | None]:
        source = sources.get(row.queue_source_id)
        if source is None:
            return None, None
        sha256, plate_meta = source
        if plate_meta is None and previous is not None and previous.file_hash == sha256 and not option_two:
            plate_meta = previous.file_metadata if isinstance(previous.file_metadata, dict) else None
        return sha256, plate_meta

    def placed(row, table: Table, printer_id: int | None) -> JobMove:
        old_plate = row.plate_id or 0
        job = JobMove(
            table,
            row.id,
            "untouched",
            None,
            old_plate,
            None,
            line_id=row.project_line_id,
            printer_id=printer_id,
            queue_id=row.queue_id if table == "print_queue" else None,
            position=row.position or 0,
        )
        if table == "print_queue" and row.status != "pending":
            job.reason = "printing"
            return job
        if row.archive_id is not None:
            job.reason = "archive_source"
            return job
        if (table == "print_queue" and not allows(scope, printer_id)) or (
            not can_update_all and row.created_by_id != actor_id
        ):
            job.reason = "not_in_scope"
            return job
        sha256, old_meta = old_meta_of(row)
        if sha256 is None:
            job.reason = "no_own_copy"
            return job
        new_plate = pairing.new_plate(sha256, old_meta, old_plate)
        job.new_plate = new_plate
        job.checked = old_meta is not None and (option_two or (previous is not None and previous.file_hash == sha256))
        if new_plate is not None and old_meta is not None:
            job.parts = _parts_against(old_meta, old_plate, target_meta, new_plate)
        job.action = "decide"
        if new_plate is None:
            job.reason, job.options = "plate_unpaired", list(KEEP_OR_CANCEL)
            return job
        if not plate_sliced(target_meta, target.file_type, new_plate):
            job.reason, job.options = "plate_unsliced", list(KEEP_OR_CANCEL)
            return job
        old_slots = _slots(old_meta, old_plate)
        fits = old_slots is not None and old_slots == _slots(target_meta, new_plate)
        job.fits = fits
        if table == "print_queue":
            printer = printers.get(printer_id)
            if printer is not None:
                from backend.app.services.printer_manager import printer_manager

                effective = printer_manager.effective_model_for(printer.id, printer.model)
                nozzle_changed = old_meta is not None and _nozzle(old_meta) != new_nozzle
                if model_compatibility(new_model, effective) == "incompatible" or nozzle_changed:
                    job.reason, job.options = "model_mismatch", list(KEEP_AUTO_OR_CANCEL)
                    return job
            pinned, rack = _printer_pins(row)
            if not fits and pinned:
                job.reason, job.options = "overrides_do_not_fit", list(KEEP_MOVE_OR_CANCEL)
                return job
            if not fits and rack:
                job.reason, job.options = "rack_choice", list(KEEP_MOVE_OR_CANCEL)
                return job
            if (
                printer is not None
                and printer.swap_mode_enabled
                and row.execute_swap_macros
                and swap_fact.value is None
            ):
                job.reason, job.options = "swap_unknown", list(KEEP_MOVE_OR_CANCEL)
                return job
            job.recomputed = _recomputed_printer(row, new_plate, target_meta, fits)
        else:
            if not fits and _decode(row.filament_overrides):
                job.reason, job.options = "overrides_do_not_fit", list(KEEP_MOVE_OR_CANCEL)
                return job
            job.recomputed = _recomputed_auto(row, new_plate, old_meta, target_meta)
        job.action, job.reason = "move", None
        return job

    jobs = [placed(row, "print_queue", printer_id) for row, printer_id in printer_rows]
    jobs += [placed(row, "auto_queue", None) for row in auto_rows]
    # A decided row shows what a "move" would write, so the operator sees it before choosing.
    rows_by_key = {("print_queue", row.id): row for row, _ in printer_rows} | {
        ("auto_queue", row.id): row for row in auto_rows
    }
    for job in jobs:
        if job.action == "decide" and not job.recomputed and job.new_plate is not None:
            row = rows_by_key[(job.table, job.id)]
            job.recomputed = (
                _recomputed_printer(row, job.new_plate, target_meta, False)
                if job.table == "print_queue"
                else _recomputed_auto(row, job.new_plate, old_meta_of(row)[1], target_meta)
            )

    lines, line_rows = await _line_moves(db, file, target, target_meta, jobs, dict(decide or {}), option_two)
    held = sorted({job.printer_id for job in jobs if job.table == "print_queue" and job.action != "untouched"} - {None})
    plates = [
        {"index": index, **plate_summary(target_meta, index, target.file_type)} for index in _plates_of(target_meta)
    ]
    # What the preview read AND what it concluded: a product recomposed, or a snapshot described, since the preview
    # is another move under the same rows, and the operator did not see it.
    revision = digest(
        {
            "computed": [[asdict(job) for job in jobs], [asdict(line) for line in lines], plates],
            "file": identity_token(file),
            "target": identity_token(target) if option_two else None,
            "epoch": current_epoch(),
            "previous": [previous.file_hash, previous.plate_pairs] if previous is not None else None,
            "rows": sorted(
                [["print_queue", row.id, row_basis(row)] for row, _ in printer_rows]
                + [["auto_queue", row.id, row_basis(row)] for row in auto_rows]
            ),
            "lines": sorted([line.id, row_basis(line)] for line in line_rows),
        }
    )
    return MigrationPreview(
        revision=revision,
        file_id=file.id,
        replacement_id=target.id if option_two else None,
        plates=plates,
        jobs=jobs,
        lines=lines,
        held_printers=held,
    )


def _moving(job: JobMove, decide: Mapping[str, str]) -> bool:
    if job.action in ("move", "remove"):
        return True
    return job.action == "decide" and decide.get(f"{job.table}:{job.id}") in ("move", "to_auto")


def _leaving(job: JobMove, decide: Mapping[str, str]) -> bool:
    """Moving, or cancelled by the operator: either way it no longer prints the old bytes for its line."""
    return _moving(job, decide) or (job.action == "decide" and decide.get(f"{job.table}:{job.id}") == "cancel")


async def _target_candidates(
    db: AsyncSession, file: LibraryFile, target: LibraryFile, target_meta: Mapping, product_ids: list[int]
) -> dict[int, list]:
    """``product_id → [(plate, file, recipe)]`` of the NEW version's plates — the only plates that may cover a
    line's remaining need. The current file's own plates (option I), or — for a replacement — the old file's
    product plates carried over to the replacement's plates by content."""
    from backend.app.services.product_composition import recipe_for, recipes_for_products

    products = (
        (
            await db.execute(
                select(Product)
                .where(Product.id.in_(product_ids))
                .options(selectinload(Product.plates), selectinload(Product.parts))
            )
        )
        .scalars()
        .all()
    )
    if target.id == file.id:
        recipes = await recipes_for_products(db, products)
        return {
            product_id: [row for row in rows if row[0].library_file_id == file.id]
            for product_id, rows in recipes.items()
        }
    pairs = pair_plates(plate_sets(dict(file.file_metadata or {})), plate_sets(dict(target_meta))).pairs
    out: dict[int, list] = {}
    for product in products:
        for linked in product.plates:
            if linked.library_file_id != file.id:
                continue
            new_index = 0 if linked.plate_index == 0 else pairs.get(linked.plate_index)
            if new_index is None:
                continue
            stand_in = SimpleNamespace(
                id=linked.id, product_id=product.id, library_file_id=target.id, plate_index=new_index
            )
            recipe = recipe_for(stand_in, dict(target_meta), target.file_type, product.parts)
            out.setdefault(product.id, []).append((stand_in, target, recipe))
    return out


async def _line_moves(
    db: AsyncSession,
    file: LibraryFile,
    target: LibraryFile,
    target_meta: Mapping,
    jobs: list[JobMove],
    decide: Mapping[str, str],
    option_two: bool,
) -> tuple[list[LineMove], list[ProjectLine]]:
    from backend.app.services.order_metrics import attribute, batch_contexts, line_accepts_materials
    from backend.app.services.plan_engine import counted_parts_by_line, cover, line_yield, queued_yield_by_line
    from backend.app.services.product_composition import recipes_for_products

    line_ids = sorted({job.line_id for job in jobs if job.line_id is not None and job.action != "untouched"})
    if not line_ids:
        return [], []
    line_rows = list(
        (await db.execute(select(ProjectLine).where(ProjectLine.id.in_(line_ids)).order_by(ProjectLine.id))).scalars()
    )
    contexts = await batch_contexts(db, sorted({line.project_id for line in line_rows}))
    figures_by_project = {ctx.project.id: attribute(ctx)[0] for ctx in contexts}
    figures = {line_id: figs for by_line in figures_by_project.values() for line_id, figs in by_line.items()}
    counted_by_line = counted_parts_by_line(figures_by_project)
    products_by_id = {pid: product for ctx in contexts for pid, product in ctx.products_by_id.items()}
    recipes_by_product = await recipes_for_products(db, products_by_id.values())
    leaving = [job for job in jobs if _leaving(job, decide)]
    staying = await queued_yield_by_line(
        db,
        recipes_by_product,
        line_rows,
        counted_by_line,
        exclude_auto_ids=tuple(job.id for job in leaving if job.table == "auto_queue"),
        exclude_printer_ids=tuple(job.id for job in leaving if job.table == "print_queue"),
    )
    candidates_by_product = await _target_candidates(
        db, file, target, target_meta, sorted({line.product_id for line in line_rows})
    )
    moves: list[LineMove] = []
    for line in line_rows:
        figs = figures.get(line.id)
        if figs is None:
            continue
        counted = counted_by_line.get(line.id) or set()
        parts = [pf for pf in figs.parts if pf.per > 0]
        already = staying.get(line.id) or {}
        need_parts = {pf.part_id: max(0, pf.remaining - pf.in_progress - already.get(pf.part_id, 0)) for pf in parts}
        need = max((math.ceil(need_parts[pf.part_id] / pf.per) for pf in parts), default=0)
        candidates = candidates_by_product.get(line.product_id) or []

        def recipe_at(index: int | None, candidates=candidates):
            exact = next((rec for plate, _f, rec in candidates if plate.plate_index == index), None)
            return exact or next((rec for plate, _f, rec in candidates if plate.plate_index == 0), None)

        moving = [job for job in jobs if job.line_id == line.id and _moving(job, decide)]
        yields = {}
        for job in moving:
            recipe = recipe_at(job.new_plate)
            yields[(job.table, job.id)] = Counter(line_yield(recipe, counted)) if recipe is not None else Counter()
        total: Counter = Counter()
        for got in yields.values():
            total.update(got)
        short = {pid: max(0, n - total.get(pid, 0)) for pid, n in need_parts.items()}
        add: list[dict] = []
        removed: list[tuple[str, int]] = []
        if any(short.values()):
            usable = [row for row in candidates if row[2].sliced and line_accepts_materials(line, row[2].materials)]
            rows, _surplus, _stopped = cover(short, usable, counted, None)
            by_plate = {plate.id: plate.plate_index for plate, _f, _r in usable}
            add = [
                {"product_plate_id": row.plate_id, "plate_index": by_plate.get(row.plate_id, 0), "quantity": row.count}
                for row in rows
                if row.count > 0
            ]
        else:
            # Over-covered: the AutoQueue before a printer's queue, the tail before the head (plan decision).
            for job in sorted(moving, key=lambda j: (0 if j.table == "auto_queue" else 1, -j.position, -j.id)):
                without = total - yields[(job.table, job.id)]
                if all(without.get(pid, 0) >= n for pid, n in need_parts.items()):
                    total = without
                    removed.append((job.table, job.id))
        removed_set = set(removed)
        for job in moving:
            if (job.table, job.id) in removed_set and job.action == "move":
                job.action, job.reason = "remove", "line_covered"
        moves.append(
            LineMove(
                line_id=line.id,
                need=need,
                keep_ids=[(job.table, job.id) for job in moving if (job.table, job.id) not in removed_set],
                add=add,
                remove=removed,
            )
        )
    return moves, line_rows


# --- the apply --------------------------------------------------------------------------------------------------------

#: What a refused apply says; the frontend reacts to the code (``{"error": code, "message": …}``).
VERSION_MIGRATION_MESSAGES = {
    "version_preview_changed": "The queue or the file changed since the preview. Nothing was moved; review it again.",
    "version_migration_too_large": "More than 500 queue jobs wait on this file, too many to move at once. They keep printing the version they were queued with.",
    "version_folder_linked": (
        "This file belongs to a product through its folder, which would link it again. "
        "Unlink the folder from the product first."
    ),
}


class VersionPreviewChanged(Exception):
    """Something the preview was computed from changed: nothing is written."""


class VersionFolderLinked(Exception):
    """A replacement of a file a product reaches through its folder: the folder would link the old file again."""


@dataclass
class MigrationDecisions:
    revision: str
    #: ``"print_queue:12" → keep | move | to_auto | cancel`` for the rows that wait for a decision.
    decide: dict[str, str] = field(default_factory=dict)


@dataclass
class MigrationResult:
    moved: int
    added: int
    removed: int
    kept: int


async def _before_commit(db: AsyncSession) -> None:
    """The last step inside the apply's transaction, before its commit — a seam for tests."""


@dataclass
class _Work:
    """What one apply writes, read off its preview."""

    moves: list[JobMove]
    to_auto: list[JobMove]
    removals: list[JobMove]
    adds: list[tuple[LineMove, dict]]
    kept: int

    @property
    def needs_bytes(self) -> bool:
        return bool(self.moves or self.to_auto or self.adds)

    @property
    def empty(self) -> bool:
        return not (self.moves or self.to_auto or self.removals or self.adds)


def _work(pre: MigrationPreview, decide: Mapping[str, str]) -> _Work:
    moves, to_auto, removals = [], [], []
    kept = 0
    for job in pre.jobs:
        answer = decide.get(f"{job.table}:{job.id}")
        if job.action == "move":
            moves.append(job)
        elif job.action == "remove":
            removals.append(job)
        elif job.action == "decide":
            if answer == "move" and "move" in job.options:
                moves.append(job)
            elif answer == "to_auto" and "to_auto" in job.options:
                to_auto.append(job)
            elif answer == "cancel" and "cancel" in job.options:
                removals.append(job)
            else:
                kept += 1
    adds = [(line, add) for line in pre.lines for add in line.add]
    return _Work(moves, to_auto, removals, adds, kept)


async def _lanes(db: AsyncSession, work: _Work) -> list[int]:
    """Every printer lane the apply writes in: its printer rows', and those of printer rows that name a removed
    AutoQueue row as their ancestor (the detach nulls them)."""
    lanes = {job.queue_id for job in work.moves + work.to_auto + work.removals if job.queue_id is not None}
    removed_auto = [job.id for job in work.removals if job.table == "auto_queue"]
    if removed_auto:
        lanes |= set(
            (
                await db.scalars(
                    select(PrintQueueItem.queue_id).where(PrintQueueItem.source_auto_item_id.in_(removed_auto))
                )
            ).all()
        )
    return sorted(lanes)


@dataclass
class Consequences:
    """What an apply reaches beyond the jobs it moves — each asks its own right at the door."""

    touches_lines: bool
    adds: bool
    #: ``(table, id)`` of the jobs the apply removes or the operator cancels.
    removed: list[tuple[str, int]]


def consequences(pre: MigrationPreview, decide: Mapping[str, str]) -> Consequences:
    removed = [
        job
        for job in pre.jobs
        if job.action == "remove" or (job.action == "decide" and decide.get(f"{job.table}:{job.id}") == "cancel")
    ]
    moving = [job for job in pre.jobs if _moving(job, decide)]
    return Consequences(
        touches_lines=any(job.line_id is not None for job in moving + removed)
        or any(line.add or line.remove for line in pre.lines),
        adds=any(line.add for line in pre.lines)
        or any(job.action == "decide" and decide.get(f"{job.table}:{job.id}") == "to_auto" for job in pre.jobs),
        removed=[(job.table, job.id) for job in removed],
    )


async def _folder_linked(db: AsyncSession, file: LibraryFile) -> bool:
    """Whether a product the file belongs to reaches it through the file's folder (``product_folders``)."""
    from backend.app.models.product import product_files, product_folders

    if file.folder_id is None:
        return False
    linked = select(product_files.c.product_id).where(product_files.c.library_file_id == file.id)
    return (
        await db.scalar(
            select(product_folders.c.product_id)
            .where(product_folders.c.library_folder_id == file.folder_id, product_folders.c.product_id.in_(linked))
            .limit(1)
        )
    ) is not None


async def linked_products(db: AsyncSession, file_id: int) -> set[int]:
    from backend.app.models.product import product_files

    return set(
        (await db.scalars(select(product_files.c.product_id).where(product_files.c.library_file_id == file_id))).all()
    )


@dataclass
class _Evidence:
    """What the captured bytes say, read before the publication (a ZIP parse never runs under the storage guard)."""

    requirements: dict[int, Any]
    routing: dict[int, str | None]


async def _evidence(
    db: AsyncSession, staged, target: LibraryFile, work: _Work, rows: Mapping[tuple[str, int], Any]
) -> _Evidence:
    from dataclasses import asdict

    from backend.app.services.filament_policy import decode, queue_policy
    from backend.app.services.filament_policy_write import prepare_routing
    from backend.app.services.filament_requirements import PrintRequirementsCache
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.queue_source_capture import staged_requirements
    from backend.app.utils.model_compatibility import model_compatibility

    cache = PrintRequirementsCache()
    plates = {job.new_plate or 0 for job in work.moves + work.to_auto} | {add["plate_index"] for _l, add in work.adds}
    requirements = {}
    for plate in sorted(plates):
        requirements[plate] = await staged_requirements(
            staged, cache, None, target, plate or None, allow_raw_gcode=True
        )
    routing: dict[int, str | None] = {}
    for job in work.moves:
        if job.table != "print_queue":
            continue
        row = rows[(job.table, job.id)]
        policy = queue_policy(row)
        choices = {**asdict(policy), "plate_id": job.new_plate or None, "use_ams": row.use_ams}
        if job.fits and policy.mode == "pinned":
            choices.update(ams_mapping=decode(row.ams_mapping), manual_mapping=True)
        else:
            # The operator chose to move a job whose pins no longer land: they are released, never re-aimed.
            choices.update(ams_mapping=None, manual_mapping=False)
            if not job.fits:
                choices["filament_overrides"] = []
        serialized, _plate = await prepare_routing(
            db,
            printer_id=job.printer_id,
            library_file_id=target.id,
            options=choices,
            cache=cache,
            library_file=target,
            staged=staged,
            # No door (N52 §6.3): the job keeps its author, and the background judges the new
            # bytes by that author's scope.
            filament_scope=None,
        )
        if serialized and job.printer_id is not None:
            stored = json.loads(serialized)
            printer = await db.get(Printer, job.printer_id)
            effective = printer_manager.effective_model_for(job.printer_id, printer.model) if printer else None
            reqs = requirements.get(job.new_plate or 0)
            stored["exact_model"] = model_compatibility(reqs.model if reqs else None, effective) == "exact"
            serialized = json.dumps(stored)
        routing[job.id] = serialized
    return _Evidence(requirements, routing)


def _file_facts(reqs) -> dict:
    """The AutoQueue columns a plate's requirements decide (``build_auto_queue_rows``' own reading)."""
    return {
        "required_filament_types": json.dumps(list(dict.fromkeys(f["type"] for f in reqs.used_filaments))),
        "print_time_seconds": reqs.print_time_seconds,
    }


async def apply(
    *,
    library_file_id: int,
    replacement_file_id: int | None,
    decisions: MigrationDecisions,
    actor_id: int | None,
    can_update_all: bool,
    scope: frozenset[int] | None,
) -> MigrationResult:
    """Move the file's waiting work as the preview with ``decisions.revision`` said — all of it or nothing.

    One capture of the new bytes before any transaction; then one publication: the product gates, the orders and
    their working plans, the printer lanes — and, under them, the preview computed again. A different revision is
    :class:`VersionPreviewChanged` with nothing written. The plan's publication receipts are never rewritten.
    """
    from backend.app.core import database
    from backend.app.services.queue_source_capture import capture_staged, discard_staged, plan_capture

    decide = dict(decisions.decide)

    async def fresh_preview(db: AsyncSession) -> MigrationPreview:
        return await preview(
            db,
            library_file_id=library_file_id,
            replacement_file_id=replacement_file_id,
            actor_id=actor_id,
            can_update_all=can_update_all,
            scope=scope,
            decide=decide,
        )

    async with database.async_session() as db:
        pre = await fresh_preview(db)
        if pre.revision != decisions.revision:
            raise VersionPreviewChanged()
        file = await db.get(LibraryFile, library_file_id)
        target = await db.get(LibraryFile, replacement_file_id) if replacement_file_id is not None else file
        option_two = target.id != file.id
        if option_two and await _folder_linked(db, file):
            raise VersionFolderLinked()
        work = _work(pre, decide)
        if work.empty and not option_two:
            return MigrationResult(0, 0, 0, work.kept)
        lanes = await _lanes(db, work)
        products = {line.product_id for line in await _lines_of(db, [line.line_id for line in pre.lines])}
        if option_two:
            products |= await linked_products(db, file.id) | await linked_products(db, target.id)
        projects = sorted(await _projects_of(db, pre, work))
        request = plan_capture(library_file=target) if work.needs_bytes else None
        target_id = target.id

    staged = await capture_staged(request) if request is not None else None
    try:
        evidence = None
        if staged is not None:
            async with database.async_session() as db:
                rows = await _rows_by_key(db, work)
                evidence = await _evidence(db, staged, await db.get(LibraryFile, target_id), work, rows)

        result: list[MigrationResult] = []

        async def early(session: AsyncSession) -> None:
            from backend.app.services import order_working_plan
            from backend.app.services.order_fulfilment import lock_orders
            from backend.app.services.product_gate import product_gate

            await product_gate(session, sorted(products))
            await lock_orders(session, projects)
            for project_id in projects:
                await order_working_plan.lock(session, project_id)

        async def write(session: AsyncSession, source: QueueSource | None) -> None:
            from contextlib import AsyncExitStack

            from backend.app.services.queue_ops import queue_claim_scope

            async with AsyncExitStack() as held:
                for queue_id in lanes:
                    await held.enter_async_context(queue_claim_scope(session, queue_id, process_held=True))
                await _lock_auto_rows_of(session, library_file_id)
                again = await fresh_preview(session)
                if again.revision != decisions.revision:
                    raise VersionPreviewChanged()
                file_row = await session.get(LibraryFile, library_file_id)
                target_row = await session.get(LibraryFile, target_id)
                if option_two and await _folder_linked(session, file_row):
                    raise VersionFolderLinked()
                result.append(
                    await _write(
                        session,
                        work=_work(again, decide),
                        file=file_row,
                        target=target_row,
                        source=source,
                        receipt=staged.receipt if staged is not None else None,
                        evidence=evidence,
                        actor_id=actor_id,
                        option_two=option_two,
                    )
                )
                await _before_commit(session)

        if staged is not None:
            await queue_sources.publish(staged.receipt, write, before_publish=early, process_lanes=lanes)
        else:
            from backend.app.services.queue_ops import queue_process_lanes

            async with queue_process_lanes(lanes), database.async_session() as session:
                await early(session)
                await write(session, None)
                await session.commit()
    except BaseException:
        await discard_staged(staged)
        raise
    return result[0]


async def _lock_auto_rows_of(db: AsyncSession, file_id: int) -> None:
    """Every AutoQueue row the apply may write, locked once, ascending, before the preview is read again — the
    file's waiting rows, its printer jobs' ancestors, companions and back-references (``queue_counters.
    lock_auto_rows``: one complete set per transaction). The detach helpers then ask for rows already held."""
    from backend.app.services.queue_counters import companion_auto_ids, lock_auto_rows

    waiting = set(
        await db.scalars(
            select(AutoQueueItem.id).where(AutoQueueItem.library_file_id == file_id, *awaiting_auto_row_conditions())
        )
    )
    jobs = (
        await db.execute(
            select(PrintQueueItem.id, PrintQueueItem.source_auto_item_id).where(
                PrintQueueItem.library_file_id == file_id, PrintQueueItem.status == "pending"
            )
        )
    ).all()
    job_ids = [job_id for job_id, _ in jobs]
    ancestors = {ancestor for _, ancestor in jobs if ancestor is not None}
    backrefs: set[int] = set()
    companions: list[int] = []
    if job_ids:
        backrefs = set(await db.scalars(select(AutoQueueItem.id).where(AutoQueueItem.assigned_to_item_id.in_(job_ids))))
        companions = await companion_auto_ids(db, job_ids)
    await lock_auto_rows(db, waiting | ancestors | backrefs | set(companions))


async def _lines_of(db: AsyncSession, ids: list[int]) -> list[ProjectLine]:
    if not ids:
        return []
    return list((await db.scalars(select(ProjectLine).where(ProjectLine.id.in_(sorted(set(ids)))))).all())


async def _rows_by_key(db: AsyncSession, work: _Work) -> dict[tuple[str, int], Any]:
    jobs = work.moves + work.to_auto + work.removals
    out: dict[tuple[str, int], Any] = {}
    printer_ids = [job.id for job in jobs if job.table == "print_queue"]
    auto_ids = [job.id for job in jobs if job.table == "auto_queue"]
    if printer_ids:
        for row in (await db.scalars(select(PrintQueueItem).where(PrintQueueItem.id.in_(printer_ids)))).all():
            out[("print_queue", row.id)] = row
    if auto_ids:
        for row in (await db.scalars(select(AutoQueueItem).where(AutoQueueItem.id.in_(auto_ids)))).all():
            out[("auto_queue", row.id)] = row
    return out


async def _projects_of(db: AsyncSession, pre: MigrationPreview, work: _Work) -> set[int]:
    rows = await _rows_by_key(db, work)
    projects = {row.project_id for row in rows.values() if row.project_id is not None}
    for line in await _lines_of(db, [line.line_id for line in pre.lines]):
        projects.add(line.project_id)
    return projects


async def _write(
    db: AsyncSession,
    *,
    work: _Work,
    file: LibraryFile,
    target: LibraryFile,
    source: QueueSource | None,
    receipt,
    evidence: _Evidence | None,
    actor_id: int | None,
    option_two: bool,
) -> MigrationResult:
    """Every write of one apply, inside its transaction and lanes."""
    from backend.app.services import order_journal
    from backend.app.services.queue_counters import (
        detach_auto_queue_refs,
        detach_print_queue_refs,
        update_queue_counters,
    )

    rows = await _rows_by_key(db, work)
    per_project: dict[int, Counter] = {}

    def count(project_id: int | None, what: str, n: int = 1) -> None:
        if project_id is not None:
            per_project.setdefault(project_id, Counter())[what] += n

    snapshot = queue_sources.snapshot_for(receipt, source) if source is not None else None
    touched_lanes: set[int] = set()
    for job in work.moves:
        row = rows[(job.table, job.id)]
        reqs = evidence.requirements[job.new_plate or 0]
        if job.table == "print_queue":
            _move_printer_row(row, job, target, source, snapshot, evidence.routing.get(job.id))
            touched_lanes.add(row.queue_id)
            if row.source_auto_item_id is not None:
                ancestor = await db.get(AutoQueueItem, row.source_auto_item_id)
                if ancestor is not None:
                    _move_auto_row(ancestor, job, target, source, snapshot, reqs)
        else:
            _move_auto_row(row, job, target, source, snapshot, reqs)
        count(row.project_id, "moved")
    for job in work.to_auto:
        row = rows[(job.table, job.id)]
        reqs = evidence.requirements[job.new_plate or 0]
        await _to_auto(db, row, job, target, source, receipt, reqs)
        touched_lanes.add(row.queue_id)
        count(row.project_id, "moved")
    for job in work.removals:
        row = rows[(job.table, job.id)]
        if job.table == "print_queue":
            touched_lanes.add(row.queue_id)
            await detach_print_queue_refs(db, [row.id])
        else:
            await detach_auto_queue_refs(db, [row.id])
        await db.delete(row)
        count(row.project_id, "removed")
    added = 0
    if work.adds:
        lines = {line.id: line for line in await _lines_of(db, [move.line_id for move, _add in work.adds])}
        actor = None
        if actor_id is not None:
            from backend.app.models.user import User

            actor = await db.get(User, actor_id)
        for line_move, add in work.adds:
            line = lines[line_move.line_id]
            built = await _add_for_line(db, line, add, target, source, receipt, evidence, actor)
            added += len(built)
            count(line.project_id, "added", len(built))
    await db.flush()
    for queue_id in sorted(touched_lanes):
        await update_queue_counters(db, queue_id)
    if option_two:
        await _carry_product_links(db, file, target)
    for project_id, counted in sorted(per_project.items()):
        await order_journal.record(
            db,
            project_id,
            "version_migrated",
            {
                "file_id": file.id,
                "moved": counted["moved"],
                "added": counted["added"],
                "removed": counted["removed"],
            },
            actor_id=actor_id,
        )
    return MigrationResult(len(work.moves) + len(work.to_auto), added, len(work.removals), work.kept)


def _move_printer_row(row: PrintQueueItem, job: JobMove, target, source, snapshot, routing) -> None:
    from copy import deepcopy

    from backend.app.services.filament_policy import record_queue_source

    row.queue_source_id = source.id
    row.source_snapshot = deepcopy(snapshot)
    row.library_file_id = target.id
    row.plate_id = job.new_plate or None
    # «Remove once it prints» was of the bytes the job leaves (N07): new bytes, or another file, remove nothing.
    row.cleanup_library_identity = None
    row.filament_routing = record_queue_source(routing, source)
    if not job.fits:
        row.ams_mapping = None
        row.nozzle_mapping = None
        row.nozzle_rack_choice = None
    # The swap fact travels in the new snapshot, confirmed for the new bytes; the job's incarnation is kept — it is
    # the same job (inv-operator-swap-declaration-bound-to-bytes).
    row.waiting_reason = None
    row.waiting_reason_code = None
    row.waiting_reason_checked_at = None


def _move_auto_row(row: AutoQueueItem, job: JobMove, target, source, snapshot, reqs) -> None:
    from copy import deepcopy

    row.queue_source_id = source.id
    row.source_snapshot = deepcopy(snapshot)
    row.library_file_id = target.id
    row.plate_id = job.new_plate or None
    row.cleanup_library_identity = None  # as a printer row's (N07)
    for key, value in _file_facts(reqs).items():
        setattr(row, key, value)
    target_model = job.recomputed.get("target_model") if job.table == "auto_queue" else None
    row.target_model = target_model or (reqs.model or row.target_model)
    if not job.fits:
        row.filament_overrides = None
    row.waiting_reason = None


#: What a printer job hands to the AutoQueue row that takes it over — the fields ``queue_auto_transfer`` carries,
#: but the nozzle mapping, which was read for the old slice. Print options are not among them: the distributor
#: composes them for the printer it picks, from the creator's profile and the order's options.
_CARRIED_TO_AUTO = (
    "scheduled_time",
    "auto_off_after",
    "require_previous_success",
    "batch_id",
    "label",
    "auto_eject",
    "auto_eject_settings",
)


async def _order_overrides(db: AsyncSession, project_id: int | None) -> dict | None:
    """The order's print options, as every writer snapshots them onto a job at creation."""
    from backend.app.models.project import Project
    from backend.app.schemas.order_print_options import OrderPrintOptions

    project = await db.get(Project, project_id) if project_id is not None else None
    if project is None:
        return None
    return OrderPrintOptions(overrides=project.order_print_options or {}).model_dump()["overrides"] or None


async def _to_auto(db: AsyncSession, row: PrintQueueItem, job: JobMove, target, source, receipt, reqs) -> None:
    """A printer job whose printer the new slice is not for, written anew into the AutoQueue with the new bytes —
    an explicit row of its own, not ``queue_auto_transfer`` (spec §4). An AutoQueue ancestor is re-armed instead."""
    from copy import deepcopy
    from types import SimpleNamespace as Creator

    from backend.app.schemas.auto_queue import AutoQueueItemCreate
    from backend.app.services.auto_queue_add import build_auto_queue_rows
    from backend.app.services.queue_counters import detach_print_queue_refs

    ancestor = await db.get(AutoQueueItem, row.source_auto_item_id) if row.source_auto_item_id is not None else None
    if ancestor is not None and (ancestor.status != "assigned" or ancestor.assigned_to_item_id != row.id):
        # Not this job's to re-arm any more (a return, a cancel): the preview no longer describes the queue.
        raise VersionPreviewChanged()
    if ancestor is not None:
        _move_auto_row(ancestor, job, target, source, queue_sources.snapshot_for(receipt, source), reqs)
        ancestor.target_model = reqs.model
        ancestor.nozzle_mapping = None
        ancestor.status = "pending"
        ancestor.assigned_to_item_id = None
        ancestor.assigned_at = None
        ancestor.position = (
            await db.scalar(select(func.max(AutoQueueItem.position)).where(AutoQueueItem.status == "pending")) or 0
        ) + 1
        taken = [ancestor]
    else:
        data = AutoQueueItemCreate(
            library_file_id=target.id,
            plate_id=job.new_plate or None,
            project_id=row.project_id,
            project_line_id=row.project_line_id,
            manual_start=row.manual_start,
            execute_swap_macros=row.execute_swap_macros,
            use_ams=row.use_ams,
        )
        taken = await build_auto_queue_rows(
            db,
            data,
            receipt=receipt,
            source=source,
            resolved=[(job.new_plate or None, reqs)],
            project_id=row.project_id,
            current_user=Creator(id=row.created_by_id) if row.created_by_id is not None else None,
            library_file=target,
            order_print_options=await _order_overrides(db, row.project_id),
            batch_id=None,
        )
    for auto in taken:
        for name in _CARRIED_TO_AUTO:
            setattr(auto, name, deepcopy(getattr(row, name)))
    row.source_auto_item_id = None
    await db.flush()
    await detach_print_queue_refs(db, [row.id])
    await db.delete(row)


async def _add_for_line(db, line: ProjectLine, add: dict, target, source, receipt, evidence, actor) -> list:
    """New AutoQueue prints for an order line, written as the order's plan writes them: the operator's saved
    options for the slice's model, the order's explicit options over them, the order's snapshot on the row."""
    from backend.app.schemas.auto_queue import AutoQueueItemCreate
    from backend.app.services.auto_queue_add import build_auto_queue_rows
    from backend.app.services.order_print_options import override_options
    from backend.app.services.print_color_defaults import default_force_color_match
    from backend.app.services.print_option_defaults import preference_options

    plate = add["plate_index"] or None
    reqs = evidence.requirements[add["plate_index"]]
    overrides = await _order_overrides(db, line.project_id)
    profile = await preference_options(db, actor, reqs.model)
    options = profile.for_auto_queue() if profile else {}
    options.update(override_options(overrides, reqs.model))
    options.setdefault("force_color_match", await default_force_color_match(db))
    data = AutoQueueItemCreate(
        library_file_id=target.id,
        plate_id=plate,
        project_id=line.project_id,
        project_line_id=line.id,
        quantity=add["quantity"],
        **options,
    )
    return await build_auto_queue_rows(
        db,
        data,
        receipt=receipt,
        source=source,
        resolved=[(plate, reqs)],
        project_id=line.project_id,
        current_user=actor,
        library_file=target,
        order_print_options=overrides,
        batch_id=None,
    )


async def _carry_product_links(db: AsyncSession, file: LibraryFile, target: LibraryFile) -> None:
    """Option II: the products the old file made are the replacement's now — through their own writer, which
    moves the plates and the stored facets with them (inv-product-links-single-writer)."""
    from backend.app.services.product_sync import sync_product_for_file

    moving = await linked_products(db, file.id)
    if not moving:
        return
    already = await linked_products(db, target.id)
    await sync_product_for_file(db, library_file_id=file.id, product_ids=[])
    await sync_product_for_file(db, library_file_id=target.id, product_ids=sorted(already | moving))
