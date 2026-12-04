"""The migration wizard's preview (spec library-file-new-version r3, §4): what moving pending work to the file's
new version would do, computed and written nowhere.

Each pending job is read against its own snapshot: its plate follows the version's pairs to the new plate, and its
file-derived facts are recomputed from the new slice. A job whose pinned layout, rack pick, swap fact or model the
new plate does not fit waits for the operator's decision (default: stay). Printing, archive, foreign and
copy-less jobs are shown and never touched. An order line's need is counted by the bytes each staying job will
print, and only the new version's plates cover what is left.
"""

from __future__ import annotations

import json

import pytest

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.queue_source import QueueSource
from backend.app.services import line_config, queue_sources, version_migration
from backend.app.services.filament_policy import choices_policy, serialize_policy
from backend.app.services.printer_queues import ensure_printer_queue
from backend.app.services.swap_compatibility import write_source_declaration

pytestmark = pytest.mark.integration

CURRENT = "c" * 64
OLD = "a" * 64


def plate(index: int, names: list[str], slots: dict[int, str], seconds: int | None = 100) -> dict:
    out = {
        "index": index,
        "printable_objects": {str(index * 100 + i): name for i, name in enumerate(names, start=1)},
        "filaments": [{"slot_id": slot, "type": kind} for slot, kind in slots.items()],
    }
    if seconds is not None:
        out["print_time_seconds"] = seconds
    return out


def meta(*plates: dict, model: str = "P1S") -> dict:
    return {"sliced_for_model": model, "nozzle_diameter": 0.4, "has_sliced_gcode": True, "plates": list(plates)}


async def a_file(db, current: dict, *, old: dict | None = None, pairs: dict | None = None) -> LibraryFile:
    file = LibraryFile(
        filename="lid.gcode.3mf",
        file_path="/x/lid.gcode.3mf",
        file_hash=CURRENT,
        file_size=1,
        file_type="gcode",
        file_metadata=current,
    )
    db.add(file)
    await db.flush()
    if old is not None:
        db.add(
            LibraryFileVersion(
                library_file_id=file.id,
                file_hash=OLD,
                file_size=1,
                file_metadata=old,
                plate_pairs=pairs,
                origin="upload",
            )
        )
        await db.flush()
    return file


async def a_source(db, sha: str, plate_meta: dict | None) -> QueueSource:
    source = QueueSource(sha256=sha, size_bytes=1, relative_path=f"q/{sha}.3mf", format="3mf")
    if plate_meta is not None:
        source.plate_metadata = plate_meta
        source.metadata_version = 1
    db.add(source)
    await db.flush()
    return source


async def a_product(db, file: LibraryFile, plate_indices: list[int], parts: list[str]) -> Product:
    product = Product(name="Box")
    db.add(product)
    await db.flush()
    for key in parts:
        db.add(ProductPart(product_id=product.id, name=key, name_key=key, qty_per_unit=1))
    for index in plate_indices:
        db.add(ProductPlate(product_id=product.id, library_file_id=file.id, plate_index=index))
    await db.flush()
    return product


async def a_line(db, product: Product, quantity: int) -> ProjectLine:
    order = Project(name="Order", status="active")
    db.add(order)
    await db.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=quantity, mode="product", sort_order=0)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=None, counts=None)
    return line


def auto_routing(file) -> str:
    """What every writer stamps on a job the operator did not map by hand."""
    return serialize_policy(choices_policy({}), library_file_id=file.id)


def printer_row(printer, file, source, plate_id=1, *, position=1, line=None, **extra) -> PrintQueueItem:
    extra.setdefault("filament_routing", auto_routing(file))
    return PrintQueueItem(
        queue_id=printer.id,
        library_file_id=file.id,
        queue_source_id=source.id if source is not None else None,
        plate_id=plate_id,
        status=extra.pop("status", "pending"),
        position=position,
        project_id=line.project_id if line is not None else None,
        project_line_id=line.id if line is not None else None,
        **extra,
    )


def auto_row(file, source, plate_id=1, *, position=1, line=None, **extra) -> AutoQueueItem:
    return AutoQueueItem(
        library_file_id=file.id,
        queue_source_id=source.id if source is not None else None,
        plate_id=plate_id,
        status="pending",
        position=position,
        project_id=line.project_id if line is not None else None,
        project_line_id=line.id if line is not None else None,
        **extra,
    )


async def a_printer(printer_factory, db, **kwargs):
    printer = await printer_factory(**kwargs)
    await ensure_printer_queue(db, printer.id)
    await db.flush()
    return printer


async def run(db, file, **kwargs) -> version_migration.MigrationPreview:
    await db.flush()
    return await version_migration.preview(db, library_file_id=file.id, replacement_file_id=None, **kwargs)


def by_row(preview) -> dict[tuple[str, int], version_migration.JobMove]:
    return {(job.table, job.id): job for job in preview.jobs}


async def test_preview_moves_pending_job_one_to_one_and_recomputes_mapping(db_session, printer_factory):
    old = meta(plate(1, ["lid"] * 4, {1: "PLA"}))
    new = meta(plate(1, ["lid"] * 6, {1: "PLA", 2: "PETG"}, seconds=250), model="P1P")
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    on_printer = printer_row(printer, file, source, ams_mapping=json.dumps([0]))
    auto = auto_row(file, source, target_model="P1S", required_filament_types=json.dumps(["PLA"]), print_time_seconds=1)
    db_session.add_all([on_printer, auto])

    preview = await run(db_session, file)

    rows = by_row(preview)
    moved = rows[("print_queue", on_printer.id)]
    assert (moved.action, moved.old_plate, moved.new_plate) == ("move", 1, 1)
    assert moved.recomputed["plate_id"] == 1
    assert moved.recomputed["print_time_seconds"] == 250
    assert moved.recomputed["filament_slots"] == {1: "PLA", 2: "PETG"}
    assert moved.recomputed["ams_mapping"] is None  # the slots changed: the dispatcher plans the mapping again
    queued = rows[("auto_queue", auto.id)]
    assert queued.action == "move"
    assert queued.recomputed["required_filament_types"] == ["PLA", "PETG"]
    assert queued.recomputed["print_time_seconds"] == 250
    assert queued.recomputed["target_model"] == "P1P"
    assert preview.held_printers == [printer.id]


async def test_preview_order_line_need_counts_old_jobs_by_snapshot(db_session):
    old = meta(plate(1, ["lid"] * 4, {1: "PLA"}))
    new = meta(plate(1, ["lid"] * 6, {1: "PETG"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    product = await a_product(db_session, file, [1], ["lid"])
    line = await a_line(db_session, product, 20)
    source = await a_source(db_session, OLD, old)
    # Three old jobs pin PLA to slot 1; the new plate prints PETG there, so each waits for a decision and stays.
    pinned = json.dumps([{"slot_id": 1, "type": "PLA"}])
    db_session.add_all([auto_row(file, source, position=n, line=line, filament_overrides=pinned) for n in range(1, 4)])

    preview = await run(db_session, file)

    assert {job.action for job in preview.jobs} == {"decide"}
    assert {job.reason for job in preview.jobs} == {"overrides_do_not_fit"}
    (moves,) = preview.lines
    assert moves.line_id == line.id
    assert moves.need == 8  # 20 − 3 × 4 by their own bytes
    assert [(add["plate_index"], add["quantity"]) for add in moves.add] == [(1, 2)]
    assert moves.remove == [] and moves.keep_ids == []


async def test_preview_line_with_more_work_than_it_needs_removes_auto_tail_first(db_session, printer_factory):
    old = meta(plate(1, ["lid"] * 4, {1: "PLA"}))
    new = meta(plate(1, ["lid"] * 6, {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    product = await a_product(db_session, file, [1], ["lid"])
    line = await a_line(db_session, product, 12)
    source = await a_source(db_session, OLD, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    head = printer_row(printer, file, source, position=1, line=line)
    autos = [auto_row(file, source, position=n, line=line) for n in (1, 2)]
    db_session.add_all([head, *autos])

    preview = await run(db_session, file)

    (moves,) = preview.lines
    assert moves.need == 12
    # Three jobs of 6 make 18; two cover the line. The auto queue's tail goes first.
    assert moves.remove == [("auto_queue", autos[1].id)]
    assert sorted(moves.keep_ids) == sorted([("print_queue", head.id), ("auto_queue", autos[0].id)])
    assert moves.add == []
    assert by_row(preview)[("auto_queue", autos[1].id)].action == "remove"


async def test_preview_unsliced_new_plate_needs_decision(db_session):
    old = meta(plate(1, ["lid"], {1: "PLA"}), plate(2, ["knob"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}), plate(2, ["knob"], {1: "PLA"}, seconds=None))
    file = await a_file(db_session, new, old=old, pairs={"1": 1, "2": 2})
    source = await a_source(db_session, OLD, old)
    job = auto_row(file, source, plate_id=2)
    db_session.add(job)

    preview = await run(db_session, file)

    (row,) = preview.jobs
    assert (row.action, row.reason, row.new_plate) == ("decide", "plate_unsliced", 2)
    assert row.options == ["keep", "cancel"]
    assert {p["index"]: p["sliced"] for p in preview.plates} == {1: True, 2: False}


async def test_preview_unpaired_plate_needs_decision(db_session):
    old = meta(plate(1, ["lid"], {1: "PLA"}), plate(2, ["knob"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    job = auto_row(file, source, plate_id=2)
    db_session.add(job)

    (row,) = (await run(db_session, file)).jobs

    assert (row.action, row.reason, row.new_plate) == ("decide", "plate_unpaired", None)


async def test_preview_pinned_overrides_that_do_not_fit_need_decision(db_session, printer_factory):
    old = meta(plate(1, ["lid"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PETG"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    pinned = serialize_policy(choices_policy({"manual_mapping": True, "ams_mapping": [0]}), library_file_id=file.id)
    pin = printer_row(printer, file, source, position=1, filament_routing=pinned, ams_mapping=json.dumps([0]))
    rack = printer_row(printer, file, source, position=2, nozzle_rack_choice=json.dumps({"1": 2}))
    free = printer_row(printer, file, source, position=3)
    # A row written before routing intents existed is the operator's own mapping (``queue_policy``).
    legacy = printer_row(printer, file, source, position=4, filament_routing=None)
    db_session.add_all([pin, rack, free, legacy])

    rows = by_row(await run(db_session, file))

    assert (rows[("print_queue", pin.id)].action, rows[("print_queue", pin.id)].reason) == (
        "decide",
        "overrides_do_not_fit",
    )
    assert (rows[("print_queue", rack.id)].action, rows[("print_queue", rack.id)].reason) == ("decide", "rack_choice")
    assert rows[("print_queue", legacy.id)].reason == "overrides_do_not_fit"
    assert rows[("print_queue", free.id)].action == "move"


async def test_preview_pins_that_still_fit_move_with_their_mapping(db_session, printer_factory):
    old = meta(plate(1, ["lid"] * 2, {1: "PLA"}))
    new = meta(plate(1, ["lid"] * 3, {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    printer = await a_printer(printer_factory, db_session, model="P1S")
    pinned = serialize_policy(choices_policy({"manual_mapping": True, "ams_mapping": [0]}), library_file_id=file.id)
    pin = printer_row(printer, file, source, filament_routing=pinned, ams_mapping=json.dumps([0]))
    db_session.add(pin)

    (row,) = (await run(db_session, file)).jobs

    assert row.action == "move"
    assert row.recomputed["ams_mapping"] == json.dumps([0])


async def test_preview_model_mismatch_on_printer_offers_autoqueue(db_session, printer_factory):
    old = meta(plate(1, ["lid"], {1: "PLA"}), model="X1C")
    new = meta(plate(1, ["lid"], {1: "PLA"}), model="A1")
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    printer = await a_printer(printer_factory, db_session, model="X1C")
    job = printer_row(printer, file, source)
    db_session.add(job)

    (row,) = (await run(db_session, file)).jobs

    assert (row.action, row.reason) == ("decide", "model_mismatch")
    assert row.options == ["keep", "to_auto", "cancel"]


async def test_preview_unknown_swap_fact_on_swap_printer_needs_decision(db_session, printer_factory):
    old = meta(plate(1, ["lid"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    # The declaration was made for the previous bytes; nothing has said anything about the new ones yet.
    file.file_hash = OLD
    write_source_declaration(file, value=True, sha256=OLD, origin="classifier")
    file.file_hash = CURRENT
    source = await a_source(db_session, OLD, old)
    swapper = await a_printer(printer_factory, db_session, model="P1S", swap_mode_enabled=True)
    plain = await a_printer(printer_factory, db_session, model="P1S")
    on_swapper = printer_row(swapper, file, source, execute_swap_macros=True)
    on_plain = printer_row(plain, file, source, execute_swap_macros=True)
    db_session.add_all([on_swapper, on_plain])

    rows = by_row(await run(db_session, file))

    assert (rows[("print_queue", on_swapper.id)].action, rows[("print_queue", on_swapper.id)].reason) == (
        "decide",
        "swap_unknown",
    )
    assert rows[("print_queue", on_plain.id)].action == "move"


async def test_preview_leaves_printing_archive_and_foreign_jobs_untouched(db_session, printer_factory, archive_factory):
    old = meta(plate(1, ["lid"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    mine = await a_printer(printer_factory, db_session, model="P1S")
    elsewhere = await a_printer(printer_factory, db_session, model="P1S")
    archive = await archive_factory(mine.id)
    printing = printer_row(mine, file, source, position=1, status="printing")
    from_archive = printer_row(mine, file, source, position=2, archive_id=archive.id)
    out_of_scope = printer_row(elsewhere, file, source, position=1)
    foreign = printer_row(mine, file, source, position=3, created_by_id=999)
    own = printer_row(mine, file, source, position=4, created_by_id=7)
    done = printer_row(mine, file, source, position=5, status="completed")
    db_session.add_all([printing, from_archive, out_of_scope, foreign, own, done])

    rows = by_row(await run(db_session, file, actor_id=7, can_update_all=False, scope=frozenset({mine.id})))

    assert {key: (job.action, job.reason) for key, job in rows.items()} == {
        ("print_queue", printing.id): ("untouched", "printing"),
        ("print_queue", from_archive.id): ("untouched", "archive_source"),
        ("print_queue", out_of_scope.id): ("untouched", "not_in_scope"),
        ("print_queue", foreign.id): ("untouched", "not_in_scope"),
        ("print_queue", own.id): ("move", None),
    }


async def test_preview_job_without_own_copy_is_shown_not_moved(db_session):
    old = meta(plate(1, ["lid"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    job = auto_row(file, None)
    db_session.add(job)

    (row,) = (await run(db_session, file)).jobs

    assert (row.action, row.reason) == ("untouched", "no_own_copy")


async def test_preview_job_already_on_current_bytes_is_not_listed(db_session):
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new)
    source = await a_source(db_session, CURRENT, new)
    db_session.add(auto_row(file, source))

    assert (await run(db_session, file)).jobs == []


async def test_preview_revision_changes_with_epoch_and_identity(db_session):
    old = meta(plate(1, ["lid"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    job = auto_row(file, source)
    db_session.add(job)

    first = (await run(db_session, file)).revision
    assert (await run(db_session, file)).revision == first

    queue_sources.invalidate_receipts()
    after_restore = (await run(db_session, file)).revision
    assert after_restore != first

    file.file_path = "/x/moved/lid.gcode.3mf"
    moved = (await run(db_session, file)).revision
    assert moved != after_restore

    job.plate_id = None
    assert (await run(db_session, file)).revision != moved


async def test_preview_over_500_rows_refused(db_session):
    old = meta(plate(1, ["lid"], {1: "PLA"}))
    new = meta(plate(1, ["lid"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"1": 1})
    source = await a_source(db_session, OLD, old)
    db_session.add_all([auto_row(file, source, position=n) for n in range(version_migration.MAX_ROWS + 1)])

    with pytest.raises(version_migration.VersionMigrationTooLarge):
        await run(db_session, file)


@pytest.mark.parametrize("plate_id", [None, 1])
async def test_preview_single_plate_job_follows_its_pair_onto_a_split_file(db_session, plate_id):
    # A single-plate file's pair is filed under key 0; a row names plate 1, or none.
    old = meta(plate(1, ["lid"] * 4, {1: "PLA"}))
    new = meta(plate(1, ["base"], {1: "PLA"}), plate(2, ["lid"] * 6, {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"0": 2})
    source = await a_source(db_session, OLD, old)
    db_session.add(auto_row(file, source, plate_id=plate_id))

    (row,) = (await run(db_session, file)).jobs

    assert (row.action, row.new_plate) == ("move", 2)


async def test_preview_shows_each_jobs_parts_against_its_own_snapshot(db_session):
    old = meta(plate(1, ["lid"] * 4 + ["knob"], {1: "PLA"}))
    new = meta(plate(1, ["lid"] * 6 + ["handle"], {1: "PLA"}))
    file = await a_file(db_session, new, old=old, pairs={"0": 0})
    source = await a_source(db_session, OLD, old)
    db_session.add(auto_row(file, source))

    (row,) = (await run(db_session, file)).jobs

    changes = {part["key"]: (part["kind"], part["old"], part["new"]) for part in row.parts}
    assert changes == {
        "lid": ("count_changed", 4, 6),
        "knob": ("vanished", 1, 0),
        "handle": ("added", 0, 1),
    }
    assert row.checked


async def test_preview_marks_a_job_two_versions_back_as_not_checked(db_session):
    old = meta(plate(1, ["lid"] * 4, {1: "PLA"}))
    older = meta(plate(1, ["lid"] * 2, {1: "PLA"}))
    file = await a_file(db_session, meta(plate(1, ["lid"] * 6, {1: "PLA"})), old=old, pairs={"0": 0})
    source = await a_source(db_session, "b" * 64, older)
    db_session.add(auto_row(file, source))

    (row,) = (await run(db_session, file)).jobs

    assert row.action == "move" and not row.checked
    assert [(part["key"], part["old"], part["new"]) for part in row.parts] == [("lid", 2, 6)]
