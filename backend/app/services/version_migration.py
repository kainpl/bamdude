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
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy import select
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
from backend.app.services.library_version_pairing import pair_plates, plate_sets
from backend.app.services.library_versions import plate_sliced, plate_summary

#: The most queue rows one apply moves (spec §4, plan decision): more is refused, to be moved line by line.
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
    position: int = 0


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
        if old_plate == 0:
            return 0 if len(self.target_sets) <= 1 else None
        previous = self.previous
        if previous is not None and previous.file_hash == sha256:
            from backend.app.services.plan_engine import _int_pairs

            pairs = _int_pairs(previous.plate_pairs)
            if old_plate in pairs:
                return pairs[old_plate]
        if old_meta is None:
            return None
        key = json.dumps(old_meta, sort_keys=True, default=str)
        if key not in self._by_meta:
            self._by_meta[key] = pair_plates(plate_sets(dict(old_meta)), self.target_sets).pairs
        return self._by_meta[key].get(old_plate)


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
                .where(
                    AutoQueueItem.library_file_id == file_id,
                    AutoQueueItem.status == "pending",
                    AutoQueueItem.assigned_to_item_id.is_(None),
                )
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
        job.action = "decide"
        if new_plate is None:
            job.reason, job.options = "plate_unpaired", list(KEEP_OR_CANCEL)
            return job
        if not plate_sliced(target_meta, target.file_type, new_plate):
            job.reason, job.options = "plate_unsliced", list(KEEP_OR_CANCEL)
            return job
        old_slots = _slots(old_meta, old_plate)
        fits = old_slots is not None and old_slots == _slots(target_meta, new_plate)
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
    revision = digest(
        {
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
    plates = [
        {"index": index, **plate_summary(target_meta, index, target.file_type)} for index in _plates_of(target_meta)
    ]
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
