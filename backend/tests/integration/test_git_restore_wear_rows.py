"""A Git backup carries a print's wear rows with its archive, and a restore brings them back as
history (spec equipment-wear §5, «Git-бекап і відновлення»).

The rows travel exactly where the total travels: an archive the restore inserts, or an existing one
with no local stamp record and total. They come back ``restored`` -- the breakdown and its money
stay, no counter moves -- and name their instance only when it is still the same one (its serial,
else its name). Every archive the restore inserts is marked «rows written», so the missed-end sweep
never writes rows of its own over history.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.models.print_wear_row import PrintWearRow
from backend.app.models.settings import Settings
from backend.app.models.spare_parts_stock import SparePartInstallation, SparePartInstance
from backend.app.services import asset_usage, spare_parts_catalog, spare_parts_stock, wear_cost
from backend.app.services.git_backup import git_backup_service
from backend.app.services.git_restore import ARCHIVES_PATH, GitRestoreService, _CategoryTally
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import ReceiptLine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
async def _extended_maintenance(db_session):
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db_session.commit()


async def _backup(db) -> dict:
    files: dict = {}
    await git_backup_service._collect_archives(db, files)
    return files[ARCHIVES_PATH]


async def _restore(db, payload, *, overwrite=False) -> _CategoryTally:
    tally = _CategoryTally()
    await GitRestoreService()._restore_archives(db, payload, overwrite, tally, {})
    await db.commit()
    return tally


async def _drop_archives(db) -> None:
    await db.execute(PrintWearRow.__table__.delete())
    await db.execute(PrintArchive.__table__.delete())
    await db.commit()


async def _ams(db, printer_id: int, serial: str = "AMS-1") -> int:
    group = await spare_parts_catalog.create_group(
        db, name="AMS", unit="pcs", installable=True, characteristics=[], kind="ams", wear_basis="grams"
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    await db.commit()
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 0.0, serials=(serial,))], performer=NOBODY)
    received = await db.scalar(select(SparePartInstance.id).where(SparePartInstance.serial == serial))
    await spare_parts_stock.install(  # a new instance with a serial is installed by name
        db,
        printer_id=printer_id,
        item_id=item.id,
        instance_id=received,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
        ams_unit=0,
    )
    await db.commit()
    return await db.scalar(select(SparePartInstance.id).where(SparePartInstance.serial == serial))


async def _printed(archive_factory, db, printer_id: int, instance_id: int | None) -> PrintArchive:
    """A stamped print with one AMS row: 40 g at 0.1 a gram, the printer's part 2.0, the total 6.0."""
    start = datetime(2026, 12, 1, 10, 0, 0)
    archive = await archive_factory(
        printer_id,
        started_at=start,
        completed_at=start + timedelta(hours=1),
        filament_used_grams=40.0,
        wear_stamped=True,
        wear_rows_done=True,
        wear_cost=6.0,
        wear_printer_cost=2.0,
        wear_rate=2.0,
        wear_hours=1.0,
    )
    db.add(
        PrintWearRow(
            archive_id=archive.id,
            instance_id=instance_id,
            subject_code="SI-0001",
            subject_name="AMS Bambu",
            subject_serial="AMS-1",
            basis="grams",
            units=40.0,
            amount=4.0,
            rate=0.1,
        )
    )
    await db.commit()
    return archive


async def _rows(db) -> list[PrintWearRow]:
    return list((await db.execute(select(PrintWearRow).order_by(PrintWearRow.id))).scalars())


async def test_round_trip_keeps_the_breakdown_and_moves_no_counter(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    ams = await _ams(db_session, printer.id)
    await _printed(archive_factory, db_session, printer.id, ams)
    payload = await _backup(db_session)
    entry = payload["archives"][0]
    assert entry["wear_stamped"] is True
    assert entry["wear_rows"] == [
        {
            "instance_id": ams,
            "subject_code": "SI-0001",
            "subject_name": "AMS Bambu",
            "subject_serial": "AMS-1",
            "basis": "grams",
            "units": 40.0,
            "amount": 4.0,
            "rate": 0.1,
        }
    ]

    await _drop_archives(db_session)
    before = (await asset_usage.usage_of(db_session, [ams]))[ams]
    await _restore(db_session, payload)

    archive = (await db_session.execute(select(PrintArchive))).scalar_one()
    assert (archive.wear_cost, archive.wear_printer_cost, archive.wear_rows_done) == (6.0, 2.0, True)
    (row,) = await _rows(db_session)
    assert (row.instance_id, row.units, row.amount, row.rate, row.restored) == (ams, 40.0, 4.0, 0.1, True)
    assert (await asset_usage.usage_of(db_session, [ams]))[ams] == before  # history moves no counter


async def test_an_instance_that_is_another_one_now_is_not_named(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    ams = await _ams(db_session, printer.id)
    await _printed(archive_factory, db_session, printer.id, ams)
    payload = await _backup(db_session)
    payload["archives"][0]["wear_rows"][0]["subject_serial"] = "OTHER-UNIT"

    await _drop_archives(db_session)
    await _restore(db_session, payload)

    (row,) = await _rows(db_session)
    assert (row.instance_id, row.subject_serial, row.restored) == (None, "OTHER-UNIT", True)


async def test_an_existing_stamped_archive_keeps_its_rows(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    ams = await _ams(db_session, printer.id)
    archive = await _printed(archive_factory, db_session, printer.id, ams)
    payload = await _backup(db_session)
    payload["archives"][0]["wear_rows"][0]["units"] = 999.0

    await _restore(db_session, payload, overwrite=True)

    (row,) = await _rows(db_session)
    assert (row.archive_id, row.units, row.restored) == (archive.id, 40.0, False)


async def test_an_older_bundle_restores_the_total_and_the_mark(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await _printed(archive_factory, db_session, printer.id, None)
    payload = await _backup(db_session)
    for key in ("wear_rows", "wear_printer_cost", "wear_stamped"):
        payload["archives"][0].pop(key)

    await _drop_archives(db_session)
    await _restore(db_session, payload)

    archive = (await db_session.execute(select(PrintArchive))).scalar_one()
    assert (archive.wear_cost, archive.wear_printer_cost, archive.wear_stamped, archive.wear_rows_done) == (
        6.0,
        6.0,
        True,
        True,
    )
    assert await _rows(db_session) == []


async def test_an_inserted_archive_without_wear_is_marked_too(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await archive_factory(printer.id, completed_at=datetime(2026, 12, 1, 11, 0, 0))
    payload = await _backup(db_session)

    await _drop_archives(db_session)
    await _restore(db_session, payload)

    archive = (await db_session.execute(select(PrintArchive))).scalar_one()
    assert archive.wear_rows_done is True


async def test_the_sweep_after_the_restore_writes_nothing(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    ams = await _ams(db_session, printer.id)
    # The AMS stood there long before the print: a sweep would find it used.
    await db_session.execute(
        SparePartInstallation.__table__.update().values(installed_at=datetime(2026, 1, 1, 0, 0, 0))
    )
    await db_session.commit()
    await _printed(archive_factory, db_session, printer.id, ams)
    payload = await _backup(db_session)
    await _drop_archives(db_session)
    await _restore(db_session, payload)

    written = await wear_cost.write_missed_rows(printer.id, ended_before=datetime(2027, 1, 1))

    assert written == 0
    assert len(await _rows(db_session)) == 1


async def test_a_malformed_row_is_left_out(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await _printed(archive_factory, db_session, printer.id, None)
    payload = await _backup(db_session)
    good = payload["archives"][0]["wear_rows"][0]
    payload["archives"][0]["wear_rows"] = [{**good, "units": -1}, {**good, "basis": "litres"}, good, "nonsense"]

    await _drop_archives(db_session)
    await _restore(db_session, payload)

    assert [(row.units, row.basis) for row in await _rows(db_session)] == [(40.0, "grams")]


async def test_the_plate_a_print_ran_comes_back(db_session, printer_factory, archive_factory):
    """Without it a restored archive cannot say which plate of its file it printed."""
    printer = await printer_factory()
    await archive_factory(printer.id, plate_index=2)
    payload = await _backup(db_session)
    older = {"archives": [{k: v for k, v in entry.items() if k != "plate_index"} for entry in payload["archives"]]}
    for bundle, plate in ((payload, 2), ({**payload, **older}, None)):
        await _drop_archives(db_session)
        await _restore(db_session, bundle)
        db_session.expunge_all()
        assert (await db_session.scalar(select(PrintArchive))).plate_index == plate
