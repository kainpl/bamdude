"""The migration wizard's apply (spec library-file-new-version r3, §4): one capture of the new bytes, one
transaction, every lane held, the preview computed again under the locks.

Nothing is written when anything moved since the preview (a row, the file, a restore's epoch) or when any step
fails; the order journal says what happened; an AutoQueue ancestor follows its printer job; the new snapshot
carries the swap fact confirmed for the new bytes. A replacement file takes the product links with the jobs.
"""

from __future__ import annotations

import hashlib
import io
import json
import time
import uuid
import zipfile
from xml.etree.ElementTree import Element, SubElement, tostring

import pytest
from sqlalchemy import func, insert, select

from backend.app.core.config import settings
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.order_working_plan import OrderWorkingPlan
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import Product, ProductPart, ProductPlate, product_files, product_folders
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.queue_source import QueueSource
from backend.app.services import line_config, queue_ops, queue_sources, version_migration
from backend.app.services.filament_policy import choices_policy, serialize_policy
from backend.app.services.printer_queues import ensure_printer_queue
from backend.app.services.swap_compatibility import snapshot_fact, write_source_declaration
from backend.tests.integration.test_swap_library_ingest import clean_spool_state, sessions  # noqa: F401

pytestmark = pytest.mark.integration


def sliced(plates: dict[int, tuple[list[str], dict[int, str]]], *, model: str = "C12") -> bytes:
    """A sliced 3MF the library's extractor and the queue's requirement reader both understand."""
    root = Element("config")
    for index, (names, slots) in plates.items():
        plate = SubElement(root, "plate")
        for key, value in (("index", index), ("printer_model_id", model), ("prediction", 600), ("weight", "5")):
            SubElement(plate, "metadata", key=key, value=str(value))
        for i, name in enumerate(names, start=1):
            SubElement(plate, "object", identify_id=str(index * 100 + i), name=name, skipped="false")
        for slot, kind in slots.items():
            SubElement(plate, "filament", id=str(slot), type=kind, color="#FF0000", used_g="2.0")
    with io.BytesIO() as buffer:
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("Metadata/slice_info.config", tostring(root, encoding="utf-8"))
            for index in plates:
                zf.writestr(f"Metadata/plate_{index}.gcode", f"; printer_model = {model}\n; plate {index}\n")
        return buffer.getvalue()


def described(data: bytes) -> dict:
    """The metadata the library stores for these bytes."""
    from backend.app.api.routes.library import _without_print_name
    from backend.app.services.library_file_preparation import prepare_file

    scratch = settings.library_dir / f".meta-{uuid.uuid4().hex}.3mf"
    scratch.parent.mkdir(parents=True, exist_ok=True)
    scratch.write_bytes(data)
    try:
        return _without_print_name(prepare_file(scratch, root=scratch.parent).metadata)
    finally:
        scratch.unlink()


async def a_file(db, current: bytes, *, previous: bytes | None = None, pairs: dict | None = None) -> LibraryFile:
    from backend.app.api.routes.library import get_library_files_dir, to_relative_path

    path = get_library_files_dir() / f"{uuid.uuid4().hex}.3mf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(current)
    file = LibraryFile(
        filename="lid.gcode.3mf",
        file_path=to_relative_path(path),
        file_type="gcode",
        file_size=len(current),
        file_hash=hashlib.sha256(current).hexdigest(),
        file_metadata=described(current),
    )
    db.add(file)
    await db.flush()
    if previous is not None:
        db.add(
            LibraryFileVersion(
                library_file_id=file.id,
                file_hash=hashlib.sha256(previous).hexdigest(),
                file_size=len(previous),
                file_metadata=described(previous),
                plate_pairs=pairs,
                origin="upload",
            )
        )
        await db.flush()
    return file


async def old_source(db, data: bytes) -> QueueSource:
    sha = hashlib.sha256(data).hexdigest()
    source = QueueSource(
        sha256=sha, size_bytes=len(data), relative_path=f"queue-sources/objects/{sha}.3mf", format="3mf"
    )
    source.plate_metadata = described(data)
    source.metadata_version = 1
    db.add(source)
    await db.flush()
    return source


async def a_printer(printer_factory, db, **kwargs):
    printer = await printer_factory(**{"model": "P1S", **kwargs})
    await ensure_printer_queue(db, printer.id)
    await db.flush()
    return printer


def printer_row(printer, file, source, plate_id=1, *, position=1, line=None, **extra) -> PrintQueueItem:
    extra.setdefault("filament_routing", serialize_policy(choices_policy({}), library_file_id=file.id))
    return PrintQueueItem(
        queue_id=printer.id,
        library_file_id=file.id,
        queue_source_id=source.id,
        plate_id=plate_id,
        status="pending",
        position=position,
        project_id=line.project_id if line is not None else None,
        project_line_id=line.id if line is not None else None,
        **extra,
    )


def auto_row(file, source, plate_id=1, *, position=1, line=None, **extra) -> AutoQueueItem:
    return AutoQueueItem(
        library_file_id=file.id,
        queue_source_id=source.id,
        plate_id=plate_id,
        status=extra.pop("status", "pending"),
        position=position,
        project_id=line.project_id if line is not None else None,
        project_line_id=line.id if line is not None else None,
        target_model="P1S",
        **extra,
    )


async def a_line(db, file: LibraryFile, quantity: int, *, plates=(1,)) -> ProjectLine:
    product = Product(name="Box")
    db.add(product)
    await db.flush()
    db.add(ProductPart(product_id=product.id, name="lid", name_key="lid", qty_per_unit=1))
    for index in plates:
        db.add(ProductPlate(product_id=product.id, library_file_id=file.id, plate_index=index))
    await db.execute(insert(product_files).values(product_id=product.id, library_file_id=file.id))
    order = Project(name="Order", status="active")
    db.add(order)
    await db.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=quantity, mode="product", sort_order=0)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=None, counts=None)
    return line


async def migrate(db, file, *, decide=None, replacement=None, before=None):
    await db.commit()
    # As the wizard does: the preview the operator applies is the one computed with their decisions.
    pre = await version_migration.preview(
        db, library_file_id=file.id, replacement_file_id=replacement.id if replacement else None, decide=decide
    )
    await db.commit()
    if before is not None:
        await before()
    return await version_migration.apply(
        library_file_id=file.id,
        replacement_file_id=replacement.id if replacement else None,
        decisions=version_migration.MigrationDecisions(pre.revision, dict(decide or {})),
        actor_id=None,
        can_update_all=True,
        scope=None,
    )


OLD = sliced({1: (["lid"] * 4, {1: "PLA"})})
NEW = sliced({1: (["lid"] * 6, {1: "PLA"})})


async def fresh(sessions, model, row_id):  # noqa: F811
    async with sessions() as db:
        return await db.get(model, row_id)


async def test_apply_moves_jobs_and_commits_once(db_session, sessions, printer_factory):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    printer = await a_printer(printer_factory, db_session)
    on_printer = printer_row(printer, file, source)
    auto = auto_row(file, source)
    db_session.add_all([on_printer, auto])

    result = await migrate(db_session, file)

    assert (result.moved, result.added, result.removed, result.kept) == (2, 0, 0, 0)
    moved = await fresh(sessions, PrintQueueItem, on_printer.id)
    queued = await fresh(sessions, AutoQueueItem, auto.id)
    async with sessions() as db:
        new_source = await db.scalar(select(QueueSource).where(QueueSource.sha256 == file.file_hash))
    assert moved.queue_source_id == queued.queue_source_id == new_source.id
    assert moved.source_snapshot["provenance"]["id"] == file.id
    assert json.loads(moved.filament_routing)["source_identity"]["queue_source_id"] == new_source.id
    assert json.loads(queued.required_filament_types) == ["PLA"]


async def test_apply_failure_writes_nothing(db_session, sessions, printer_factory, monkeypatch):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    printer = await a_printer(printer_factory, db_session)
    on_printer = printer_row(printer, file, source)
    auto = auto_row(file, source)
    db_session.add_all([on_printer, auto])

    async def fail(_db):
        raise RuntimeError("forced")

    monkeypatch.setattr(version_migration, "_before_commit", fail)
    with pytest.raises(RuntimeError, match="forced"):
        await migrate(db_session, file)

    assert (await fresh(sessions, PrintQueueItem, on_printer.id)).queue_source_id == source.id
    assert (await fresh(sessions, AutoQueueItem, auto.id)).queue_source_id == source.id
    async with sessions() as db:
        assert await db.scalar(select(QueueSource).where(QueueSource.sha256 == file.file_hash)) is None


async def test_apply_refuses_when_queue_changed_since_preview(db_session, sessions, printer_factory):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    auto = auto_row(file, source)
    db_session.add(auto)

    async def edit():
        async with sessions() as db:
            row = await db.get(AutoQueueItem, auto.id)
            row.position = 9
            await db.commit()

    with pytest.raises(version_migration.VersionPreviewChanged):
        await migrate(db_session, file, before=edit)
    assert (await fresh(sessions, AutoQueueItem, auto.id)).queue_source_id == source.id


async def test_apply_refuses_after_restore_epoch(db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    auto = auto_row(file, source)
    db_session.add(auto)

    async def restore():
        queue_sources.invalidate_receipts()

    with pytest.raises(version_migration.VersionPreviewChanged):
        await migrate(db_session, file, before=restore)
    assert (await fresh(sessions, AutoQueueItem, auto.id)).queue_source_id == source.id


async def test_apply_moves_auto_ancestor_in_same_transaction(db_session, sessions, printer_factory):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    printer = await a_printer(printer_factory, db_session)
    ancestor = auto_row(file, source, status="assigned")
    db_session.add(ancestor)
    await db_session.flush()
    on_printer = printer_row(printer, file, source, source_auto_item_id=ancestor.id)
    db_session.add(on_printer)
    await db_session.flush()
    ancestor.assigned_to_item_id = on_printer.id

    await migrate(db_session, file)

    moved = await fresh(sessions, PrintQueueItem, on_printer.id)
    parent = await fresh(sessions, AutoQueueItem, ancestor.id)
    assert parent.queue_source_id == moved.queue_source_id != source.id
    assert parent.source_snapshot["provenance"]["id"] == file.id


async def test_apply_reconfirms_swap_fact(db_session, sessions, printer_factory):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    write_source_declaration(file, value=True, sha256=file.file_hash, origin="classifier")
    source = await old_source(db_session, OLD)
    printer = await a_printer(printer_factory, db_session)
    job = printer_row(printer, file, source, source_snapshot={"version": 1, "sha256": source.sha256})
    db_session.add(job)

    await migrate(db_session, file)

    assert snapshot_fact((await fresh(sessions, PrintQueueItem, job.id)).source_snapshot).value is True


async def test_apply_follows_the_operators_decisions(db_session, sessions, printer_factory):  # noqa: F811
    old = sliced({1: (["lid"], {1: "PLA"})}, model="C12")
    new = sliced({1: (["lid"], {1: "PETG"})}, model="N2S")  # an A1: not for a P1S
    file = await a_file(db_session, new, previous=old, pairs={"1": 1})
    source = await old_source(db_session, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    to_auto = printer_row(printer, file, source, position=1)
    cancelled = printer_row(printer, file, source, position=2)
    kept = printer_row(printer, file, source, position=3)
    db_session.add_all([to_auto, cancelled, kept])
    await db_session.flush()

    result = await migrate(
        db_session,
        file,
        decide={f"print_queue:{to_auto.id}": "to_auto", f"print_queue:{cancelled.id}": "cancel"},
    )

    assert (result.moved, result.removed, result.kept) == (1, 1, 1)
    assert await fresh(sessions, PrintQueueItem, to_auto.id) is None
    assert await fresh(sessions, PrintQueueItem, cancelled.id) is None
    assert (await fresh(sessions, PrintQueueItem, kept.id)).queue_source_id == source.id
    async with sessions() as db:
        (created,) = (await db.execute(select(AutoQueueItem))).scalars().all()
        new_source = await db.scalar(select(QueueSource).where(QueueSource.sha256 == file.file_hash))
    assert created.queue_source_id == new_source.id and created.status == "pending"


async def test_apply_removed_rows_do_not_return_to_plan_draft(db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    line = await a_line(db_session, file, 6)
    source = await old_source(db_session, OLD)
    head = auto_row(file, source, position=1, line=line)
    tail = auto_row(file, source, position=2, line=line)
    db_session.add_all([head, tail])

    result = await migrate(db_session, file)

    assert (result.moved, result.removed) == (1, 1)
    assert await fresh(sessions, AutoQueueItem, tail.id) is None
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(OrderWorkingPlan)) == 0


async def test_apply_records_order_journal_event(db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    line = await a_line(db_session, file, 18)
    source = await old_source(db_session, OLD)
    db_session.add(auto_row(file, source, line=line))

    result = await migrate(db_session, file)

    assert (result.moved, result.added) == (1, 2)
    async with sessions() as db:
        (event,) = (await db.execute(select(ProjectEvent).where(ProjectEvent.kind == "version_migrated"))).scalars()
        added = await db.scalar(
            select(func.count()).select_from(AutoQueueItem).where(AutoQueueItem.project_line_id == line.id)
        )
    assert event.project_id == line.project_id
    assert event.payload == {"file_id": file.id, "moved": 1, "added": 2, "removed": 0}
    assert added == 3


async def test_apply_holds_lanes_so_dispatch_waits(db_session, sessions, printer_factory, monkeypatch):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    printer = await a_printer(printer_factory, db_session)
    db_session.add(printer_row(printer, file, source))
    held = []

    async def look(_db):
        held.append(queue_ops._queue_claim_locks[printer.id].locked())

    monkeypatch.setattr(version_migration, "_before_commit", look)
    await migrate(db_session, file)

    assert held == [True]


async def test_option_two_moves_product_links(db_session, sessions):  # noqa: F811
    file = await a_file(db_session, OLD)
    replacement = await a_file(db_session, NEW)
    line = await a_line(db_session, file, 4)
    source = await old_source(db_session, OLD)
    job = auto_row(file, source, line=line)
    db_session.add(job)

    await migrate(db_session, file, replacement=replacement)

    async with sessions() as db:
        links = set((await db.execute(select(product_files.c.library_file_id))).scalars())
        moved = await db.get(AutoQueueItem, job.id)
    assert links == {replacement.id}
    assert moved.library_file_id == replacement.id


async def test_option_two_refuses_folder_linked_file(db_session, sessions):  # noqa: F811
    folder = LibraryFolder(name="Lids")
    db_session.add(folder)
    await db_session.flush()
    file = await a_file(db_session, OLD)
    file.folder_id = folder.id
    replacement = await a_file(db_session, NEW)
    line = await a_line(db_session, file, 4)
    await db_session.execute(insert(product_folders).values(product_id=line.product_id, library_folder_id=folder.id))
    source = await old_source(db_session, OLD)
    job = auto_row(file, source, line=line)
    db_session.add(job)

    with pytest.raises(version_migration.VersionFolderLinked):
        await migrate(db_session, file, replacement=replacement)
    assert (await fresh(sessions, AutoQueueItem, job.id)).library_file_id == file.id


async def test_apply_500_rows_on_sqlite_under_10s(db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    db_session.add_all([auto_row(file, source, position=n) for n in range(version_migration.MAX_ROWS)])

    started = time.monotonic()
    result = await migrate(db_session, file)

    assert result.moved == version_migration.MAX_ROWS
    assert time.monotonic() - started < 10


async def test_apply_keeps_the_moved_jobs_incarnation(db_session, sessions, printer_factory):  # noqa: F811
    # The row is the same job on new bytes: its incarnation is kept, or a later transfer or refresh refuses it.
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    printer = await a_printer(printer_factory, db_session)
    job = printer_row(printer, file, source)
    db_session.add(job)
    await db_session.flush()
    identity = job.swap_declaration_identity
    assert identity

    await migrate(db_session, file)

    assert (await fresh(sessions, PrintQueueItem, job.id)).swap_declaration_identity == identity


async def test_apply_locks_every_auto_row_once_whatever_the_order(db_session, sessions, printer_factory):  # noqa: F811
    # Dispatch follows position, not id: the lower printer row may hold the higher AutoQueue ancestor. Removing
    # both locks the complete set first, ascending — never one ancestor after a higher one.
    old = sliced({1: (["lid"], {1: "PLA"}), 2: (["knob"], {1: "PLA"})})
    new = sliced({1: (["lid"], {1: "PLA"})})
    file = await a_file(db_session, new, previous=old, pairs={"1": 1})
    source = await old_source(db_session, old)
    printer = await a_printer(printer_factory, db_session)
    low_ancestor = auto_row(file, source, plate_id=2, status="assigned")
    high_ancestor = auto_row(file, source, plate_id=2, status="assigned")
    db_session.add_all([low_ancestor, high_ancestor])
    await db_session.flush()
    first = printer_row(printer, file, source, plate_id=2, position=1, source_auto_item_id=high_ancestor.id)
    second = printer_row(printer, file, source, plate_id=2, position=2, source_auto_item_id=low_ancestor.id)
    db_session.add_all([first, second])
    await db_session.flush()
    high_ancestor.assigned_to_item_id, low_ancestor.assigned_to_item_id = first.id, second.id

    result = await migrate(
        db_session, file, decide={f"print_queue:{first.id}": "cancel", f"print_queue:{second.id}": "cancel"}
    )

    assert result.removed == 2
    assert await fresh(sessions, PrintQueueItem, first.id) is None
    assert await fresh(sessions, PrintQueueItem, second.id) is None


async def test_apply_refuses_to_rearm_an_ancestor_that_moved_on(db_session, sessions, printer_factory):  # noqa: F811
    old = sliced({1: (["lid"], {1: "PLA"})}, model="C12")
    new = sliced({1: (["lid"], {1: "PLA"})}, model="N2S")  # an A1: not for a P1S
    file = await a_file(db_session, new, previous=old, pairs={"1": 1})
    source = await old_source(db_session, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    ancestor = auto_row(file, source, status="assigned")
    db_session.add(ancestor)
    await db_session.flush()
    job = printer_row(printer, file, source, source_auto_item_id=ancestor.id)
    db_session.add(job)
    await db_session.flush()
    ancestor.assigned_to_item_id = job.id

    async def returned():
        async with sessions() as db:
            row = await db.get(AutoQueueItem, ancestor.id)
            row.status = "failed"
            await db.commit()

    with pytest.raises(version_migration.VersionPreviewChanged):
        await migrate(db_session, file, decide={f"print_queue:{job.id}": "to_auto"}, before=returned)
    assert (await fresh(sessions, PrintQueueItem, job.id)).queue_source_id == source.id


ORDER_OPTIONS = {
    "P1S": {
        "bed_levelling": "off",
        "flow_cali": "off",
        "layer_inspect": False,
        "timelapse": True,
        "mesh_mode_fast_check": True,
        "gcode_injection": False,
        "nozzle_offset_cali": "off",
    }
}


async def test_apply_adds_prints_with_the_orders_print_options(db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    line = await a_line(db_session, file, 12)
    (await db_session.get(Project, line.project_id)).order_print_options = ORDER_OPTIONS
    source = await old_source(db_session, OLD)
    kept = auto_row(file, source, line=line, filament_overrides=json.dumps([{"slot_id": 1, "type": "ABS"}]))
    db_session.add(kept)
    await db_session.flush()

    result = await migrate(db_session, file)

    assert result.added >= 1
    async with sessions() as db:
        added = (await db.scalars(select(AutoQueueItem).where(AutoQueueItem.id != kept.id))).all()
    assert len(added) == result.added
    assert all(row.order_print_options["P1S"]["timelapse"] is True for row in added)
    assert all(row.timelapse is True and row.bed_levelling is False for row in added)


async def test_apply_to_auto_carries_the_orders_print_options(db_session, sessions, printer_factory):  # noqa: F811
    old = sliced({1: (["lid"], {1: "PLA"})}, model="C12")
    new = sliced({1: (["lid"], {1: "PLA"})}, model="N2S")  # an A1: not for a P1S
    file = await a_file(db_session, new, previous=old, pairs={"1": 1})
    line = await a_line(db_session, file, 1)
    options = {"A1": ORDER_OPTIONS["P1S"]}
    (await db_session.get(Project, line.project_id)).order_print_options = options
    source = await old_source(db_session, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    job = printer_row(printer, file, source, line=line, auto_eject=True)
    db_session.add(job)
    await db_session.flush()

    await migrate(db_session, file, decide={f"print_queue:{job.id}": "to_auto"})

    async with sessions() as db:
        (created,) = (await db.scalars(select(AutoQueueItem))).all()
    assert created.order_print_options["A1"]["timelapse"] is True
    assert created.auto_eject is True


async def test_apply_refuses_when_the_product_changed_since_preview(db_session, sessions):  # noqa: F811
    # The rows are the same, but the line's need is computed from the product: a different need, a different apply.
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    line = await a_line(db_session, file, 12)
    source = await old_source(db_session, OLD)
    kept = auto_row(file, source, line=line, filament_overrides=json.dumps([{"slot_id": 1, "type": "ABS"}]))
    db_session.add(kept)
    await db_session.flush()

    async def recompose():
        async with sessions() as db:
            await db.delete(await db.scalar(select(ProductPlate)))
            await db.commit()

    with pytest.raises(version_migration.VersionPreviewChanged):
        await migrate(db_session, file, before=recompose)
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(AutoQueueItem)) == 1
