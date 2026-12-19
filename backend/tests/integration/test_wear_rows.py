"""A print carries the wear of the accessories and parts it used (spec equipment-wear §5).

``wear_cost.write_rows`` writes one row per object with a basis that stood on the printer at the
print's start -- or in an accessory there -- and that the print used: an AMS when the plan fed from
its unit, another accessory every print, a named nozzle by the nozzle plan, anything else every
print; a part in an accessory only when that accessory was used. Units in the object's basis, money
at its valuation's rate (capped at the residual, NULL without one, NULL for an instance retired by
now), added to the print's ``wear_cost``. Once per print; the sweep of missed ends writes the rest.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.models.archive import PrintArchive
from backend.app.models.print_wear_row import PrintWearRow
from backend.app.models.settings import Settings
from backend.app.models.spare_parts_stock import SparePartActLine, SparePartInstallation, SparePartInstance
from backend.app.services import asset_valuations, spare_parts_catalog, spare_parts_stock, wear_cost
from backend.app.services.asset_valuations import Subject
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.print_feeds import NO_FEEDS, PrintFeeds
from backend.app.services.spare_parts_stock import Destination, ReceiptLine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

#: The print's tray plan: slot 1 from AMS unit 0's first tray, 40 g.
UNIT0 = PrintFeeds(slot_trays=[0], slot_grams={1: 40.0}, nozzle_plan=None)


def _async_url(url: str) -> str:
    """CI declares a plain ``postgresql://`` URL; the async engine needs its driver named."""
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
async def _extended_maintenance(db_session):
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db_session.commit()


async def _switch(db, on: bool) -> None:
    await db.execute(
        update(Settings).where(Settings.key == "extended_maintenance_enabled").values(value="true" if on else "false")
    )
    await db.commit()


async def _item(db, name: str, *, kind: str = "part", basis: str | None = None) -> int:
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs", installable=True, characteristics=[], kind=kind, wear_basis=basis
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    await db.commit()
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, 3, 0.0)], performer=NOBODY)
    await db.commit()
    return item.id


async def _install(db, item_id: int, *, printer_id=None, carrier=None, ams_unit=None, nozzle=None) -> int:
    """Install one new instance of ``item_id``; its instance id."""
    await spare_parts_stock.install(
        db,
        printer_id=printer_id,
        carrier_instance_id=carrier,
        item_id=item_id,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
        ams_unit=ams_unit,
        nozzle=nozzle,
    )
    await db.commit()
    return await db.scalar(
        select(SparePartInstallation.instance_id)
        .join(SparePartInstance, SparePartInstance.id == SparePartInstallation.instance_id)
        .where(SparePartInstance.item_id == item_id, SparePartInstallation.removed_at.is_(None))
        .order_by(SparePartInstallation.id.desc())
        .limit(1)
    )


async def _commission(db, instance_id: int, *, price: float, life: float) -> None:
    await asset_valuations.commission(
        db,
        Subject.instance(instance_id),
        new_price=price,
        full_life=life,
        worked=0,
        paid_price=price,
        note=None,
        performer=NOBODY,
    )
    await db.commit()


async def _print(archive_factory, printer_id: int, *, printer_part=2.0, hours=1.0, grams=40.0, **values):
    """A print that starts now -- after everything installed so far, before anything done next."""
    start = _now()
    values.setdefault("wear_stamped", True)
    return await archive_factory(
        printer_id,
        started_at=start,
        completed_at=start + timedelta(hours=1),
        filament_used_grams=grams,
        wear_hours=hours,
        wear_cost=printer_part,
        wear_printer_cost=printer_part,
        **values,
    )


async def _write(db, archive, feeds=UNIT0, **kwargs) -> int:
    written = await wear_cost.write_rows(
        db, archive.id, printer_id=archive.printer_id, feeds=feeds, record_holds=lambda: True, **kwargs
    )
    await db.commit()
    return written


async def _rows(db, archive_id: int) -> dict[int, PrintWearRow]:
    rows = (await db.execute(select(PrintWearRow).where(PrintWearRow.archive_id == archive_id))).scalars().all()
    return {row.instance_id: row for row in rows}


async def _archive(db, archive_id: int) -> PrintArchive:
    return await db.scalar(
        select(PrintArchive).where(PrintArchive.id == archive_id).execution_options(populate_existing=True)
    )


async def _farm(db, printer_id: int) -> dict[str, int]:
    """Two AMS (units 0 and 1, grams), a filter (prints) with a cassette (prints), a part (prints)
    inside AMS 1, a nozzle (hours) -- on ``printer_id``."""
    ams = await _item(db, "AMS", kind="ams", basis="grams")
    filters = await _item(db, "Filter", kind="accessory", basis="prints")
    cassette = await _item(db, "Cassette", basis="prints")
    feeder = await _item(db, "Feeder", basis="prints")
    nozzle = await _item(db, "Nozzle", basis="hours")
    farm = {
        "ams0": await _install(db, ams, printer_id=printer_id, ams_unit=0),
        "ams1": await _install(db, ams, printer_id=printer_id, ams_unit=1),
        "filter": await _install(db, filters, printer_id=printer_id),
        "nozzle": await _install(db, nozzle, printer_id=printer_id),
    }
    farm["cassette"] = await _install(db, cassette, carrier=farm["filter"])
    farm["feeder"] = await _install(db, feeder, carrier=farm["ams1"])
    await _commission(db, farm["ams0"], price=300, life=3000)
    await _commission(db, farm["nozzle"], price=30, life=600)
    return farm


async def test_rows_for_used_objects(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)

    assert await _write(db_session, archive) == 4

    rows = await _rows(db_session, archive.id)
    assert set(rows) == {farm["ams0"], farm["nozzle"], farm["filter"], farm["cassette"]}
    assert (rows[farm["ams0"]].basis, rows[farm["ams0"]].units, rows[farm["ams0"]].amount) == ("grams", 40.0, 4.0)
    assert (rows[farm["nozzle"]].basis, rows[farm["nozzle"]].units, rows[farm["nozzle"]].amount) == ("hours", 1.0, 0.05)
    assert (rows[farm["filter"]].units, rows[farm["filter"]].amount) == (1.0, None)
    assert (rows[farm["cassette"]].units, rows[farm["cassette"]].amount) == (1.0, None)
    assert rows[farm["ams0"]].subject_code.startswith("SI-")
    stored = await _archive(db_session, archive.id)
    assert stored.wear_cost == pytest.approx(2.0 + 4.05)
    assert stored.wear_printer_cost == 2.0
    assert stored.wear_rows_done


async def test_deleting_an_archive_keeps_the_wear(db_session, printer_factory, archive_factory):
    """Deleting a print's record does not un-wear an AMS: its rows leave the archive and stay in the
    counter, as a printer's counters keep a deleted print (spec §5's counter is the rows written)."""
    from backend.app.services import asset_usage
    from backend.app.services.content_delete_rows import archive_rows

    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    await _write(db_session, archive)
    before = await asset_usage.usage_of(db_session, [farm["ams0"], farm["filter"]])
    residual = await asset_valuations.residual_now(db_session, Subject.instance(farm["ams0"]))

    await archive_rows(db_session, await _archive(db_session, archive.id))
    await db_session.commit()

    assert await asset_usage.usage_of(db_session, [farm["ams0"], farm["filter"]]) == before
    assert await asset_valuations.residual_now(db_session, Subject.instance(farm["ams0"])) == residual
    detached = (await db_session.execute(select(PrintWearRow).where(PrintWearRow.archive_id.is_(None)))).scalars()
    assert {row.instance_id for row in detached} == {farm["ams0"], farm["nozzle"], farm["filter"], farm["cassette"]}


async def test_unconfigured_farm_same_cost(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    plain = await _item(db_session, "AMS", kind="ams")
    other = await _item(db_session, "Nozzle")
    await _install(db_session, plain, printer_id=printer.id, ams_unit=0)
    await _install(db_session, other, printer_id=printer.id)
    archive = await _print(archive_factory, printer.id)

    assert await _write(db_session, archive) == 0

    stored = await _archive(db_session, archive.id)
    assert stored.wear_cost == stored.wear_printer_cost == 2.0
    assert stored.wear_rows_done
    assert await _rows(db_session, archive.id) == {}


async def test_printer_without_money_still_gives_rows(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id, printer_part=None)

    await _write(db_session, archive)

    stored = await _archive(db_session, archive.id)
    assert stored.wear_printer_cost is None
    assert stored.wear_cost == pytest.approx(4.05)
    assert farm["ams0"] in await _rows(db_session, archive.id)


async def test_rows_once_and_sweep(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    # The process stopped after the stamp: the rows were never written.
    archive = await _print(archive_factory, printer.id)
    later = _now() + timedelta(days=1)

    taken = await wear_cost.write_missed_rows(printer.id, ended_before=later)

    assert taken == 1
    rows = await _rows(db_session, archive.id)
    # The archive stored no tray plan: every AMS is used, at the whole weight.
    assert rows[farm["ams0"]].units == rows[farm["ams1"]].units == 40.0
    assert farm["feeder"] in rows
    assert await wear_cost.write_missed_rows(printer.id, ended_before=later) == 0
    assert await _write(db_session, await _archive(db_session, archive.id)) == 0
    assert len(await _rows(db_session, archive.id)) == len(rows)


async def test_switch_off_marks_only(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    await _switch(db_session, False)

    assert await _write(db_session, archive) == 0

    stored = await _archive(db_session, archive.id)
    assert stored.wear_rows_done
    assert stored.wear_cost == 2.0
    await _switch(db_session, True)
    assert await wear_cost.write_missed_rows(printer.id, ended_before=_now() + timedelta(days=1)) == 0
    assert await _rows(db_session, archive.id) == {}


async def test_the_sweep_with_the_switch_off_marks_only(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    await _switch(db_session, False)

    assert await wear_cost.write_missed_rows(printer.id, ended_before=_now() + timedelta(days=1)) == 0

    assert (await _archive(db_session, archive.id)).wear_rows_done
    assert await _rows(db_session, archive.id) == {}


async def _retire(db, instance_id: int) -> int:
    installation = await db.scalar(
        select(SparePartInstallation.id).where(
            SparePartInstallation.instance_id == instance_id, SparePartInstallation.removed_at.is_(None)
        )
    )
    result = await spare_parts_stock.remove(
        db, installation, Destination(kind="retired", reason="worn out", as_loss=True), performer=NOBODY
    )
    await db.commit()
    return result.acts[-1].id


async def test_retired_instance_gets_units_only(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    # Retired after the print started, before its rows: its remainder went with it.
    await _retire(db_session, farm["ams0"])

    await _write(db_session, archive)

    row = (await _rows(db_session, archive.id))[farm["ams0"]]
    assert (row.units, row.amount) == (40.0, None)


async def test_reversed_retire_gets_money_again(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    # Retired by a replacement; the replacement reversed puts it back where it stood.
    item = await db_session.scalar(select(SparePartInstance.item_id).where(SparePartInstance.id == farm["ams0"]))
    installation = await db_session.scalar(
        select(SparePartInstallation.id).where(
            SparePartInstallation.instance_id == farm["ams0"], SparePartInstallation.removed_at.is_(None)
        )
    )
    result = await spare_parts_stock.install(
        db_session,
        printer_id=printer.id,
        item_id=item,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
        replace=(installation, Destination(kind="retired", reason="worn out")),
        ams_unit=0,
    )
    await db_session.commit()
    assert (await db_session.get(SparePartInstance, farm["ams0"])).state == "retired"
    await spare_parts_stock.reverse(db_session, result.acts[-1].id, performer=NOBODY, note=None)
    await db_session.commit()

    await _write(db_session, archive)

    assert (await _rows(db_session, archive.id))[farm["ams0"]].amount == 4.0


async def test_unknown_weight_no_gram_rows(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id, grams=None)

    await _write(db_session, archive)

    rows = await _rows(db_session, archive.id)
    assert farm["ams0"] not in rows
    assert farm["nozzle"] in rows and farm["filter"] in rows


async def test_passed_over_stop_no_gram_rows(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    # A stop nothing located: the counters passed it over, its weight is the plate's estimate.
    archive = await _print(archive_factory, printer.id, status="failed", printer_counted=True)

    await _write(db_session, archive)

    rows = await _rows(db_session, archive.id)
    assert farm["ams0"] not in rows
    assert rows[farm["filter"]].units == 1.0
    assert farm["nozzle"] in rows


async def test_stop_before_first_layer_counts_a_print_and_0_g(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(
        archive_factory, printer.id, status="cancelled", grams=0.0, printer_counted=True, printer_counted_grams=0.0
    )

    await _write(db_session, archive, PrintFeeds(slot_trays=[0], slot_grams={1: 0.0}, nozzle_plan=None))

    rows = await _rows(db_session, archive.id)
    assert (rows[farm["ams0"]].units, rows[farm["ams0"]].amount) == (0.0, 0.0)
    assert rows[farm["filter"]].units == 1.0


async def test_moved_ams_keeps_its_row(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    other = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    # Moved to another printer before the rows were written: it stood here when the print started.
    installation = await db_session.scalar(
        select(SparePartInstallation.id).where(
            SparePartInstallation.instance_id == farm["ams0"], SparePartInstallation.removed_at.is_(None)
        )
    )
    await spare_parts_stock.remove(
        db_session, installation, Destination(kind="printer", printer_id=other.id, reason="moved"), performer=NOBODY
    )
    await db_session.commit()

    await _write(db_session, archive)

    assert (await _rows(db_session, archive.id))[farm["ams0"]].units == 40.0


async def test_external_only_print_no_ams_row(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)

    await _write(db_session, archive, PrintFeeds(slot_trays=[255], slot_grams={1: 40.0}, nozzle_plan=None))

    rows = await _rows(db_session, archive.id)
    assert farm["ams0"] not in rows and farm["ams1"] not in rows and farm["feeder"] not in rows
    assert farm["filter"] in rows


async def test_no_tray_plan_every_ams(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)

    await _write(db_session, archive, NO_FEEDS)

    rows = await _rows(db_session, archive.id)
    assert rows[farm["ams0"]].units == rows[farm["ams1"]].units == 40.0
    assert farm["feeder"] in rows


async def test_unknown_unit_takes_every_ams_slot(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    ams = await _item(db_session, "AMS", kind="ams", basis="grams")
    unknown = await _install(db_session, ams, printer_id=printer.id)
    archive = await _print(archive_factory, printer.id)

    await _write(db_session, archive, PrintFeeds(slot_trays=[5, 255], slot_grams={1: 30.0, 2: 10.0}, nozzle_plan=None))

    assert (await _rows(db_session, archive.id))[unknown].units == 30.0


async def test_named_nozzle_only_its_prints(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    nozzle = await _item(db_session, "Nozzle", basis="grams")
    left = await _install(db_session, nozzle, printer_id=printer.id, nozzle="extruder:1")
    right = await _install(db_session, nozzle, printer_id=printer.id, nozzle="extruder:0")
    archive = await _print(archive_factory, printer.id)

    feeds = PrintFeeds(slot_trays=[0, 1], slot_grams={1: 30.0, 2: 10.0}, nozzle_plan={1: "extruder:1", 2: "extruder:1"})
    await _write(db_session, archive, feeds)

    rows = await _rows(db_session, archive.id)
    assert rows[left].units == 40.0
    assert right not in rows


async def test_money_is_capped_at_the_residual(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    ams = await _item(db_session, "AMS", kind="ams", basis="grams")
    unit = await _install(db_session, ams, printer_id=printer.id, ams_unit=0)
    # 10 per 100 g: 0.1 a gram, 10 left -- a 40 g print would be 4.0, one of 400 g only what is left.
    await _commission(db_session, unit, price=10, life=100)
    archive = await _print(archive_factory, printer.id, grams=400.0)

    await _write(db_session, archive, PrintFeeds(slot_trays=[0], slot_grams={1: 400.0}, nozzle_plan=None))

    assert (await _rows(db_session, archive.id))[unit].amount == 10.0
    second = await _print(archive_factory, printer.id)
    await _write(db_session, second)
    # Fully depreciated: a known 0, not an unknown.
    assert (await _rows(db_session, second.id))[unit].amount == 0.0


async def test_an_installation_after_the_start_is_not_used(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints")
    archive = await _print(archive_factory, printer.id)
    await db_session.execute(
        update(PrintArchive).where(PrintArchive.id == archive.id).values(started_at=_now() - timedelta(hours=1))
    )
    await db_session.commit()
    await _install(db_session, filters, printer_id=printer.id)

    assert await _write(db_session, await _archive(db_session, archive.id)) == 0


async def test_an_unstamped_print_gets_no_rows(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id, wear_stamped=False)

    assert await _write(db_session, archive) == 0
    assert not (await _archive(db_session, archive.id)).wear_rows_done


async def test_rows_move_the_instance_counter(db_session, printer_factory, archive_factory):
    from backend.app.services.asset_usage import usage_of

    printer = await printer_factory()
    farm = await _farm(db_session, printer.id)
    await _write(db_session, await _print(archive_factory, printer.id))

    usage = await usage_of(db_session, [farm["ams0"], farm["nozzle"], farm["filter"]])
    assert usage == {farm["ams0"]: 40.0, farm["nozzle"]: 1.0, farm["filter"]: 1.0}


async def test_readers_see_row_money(db_session, printer_factory, archive_factory):
    """Each reader of ``wear_cost`` -- the order's cost, the Stats page, MCP -- reads the print's total."""
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from backend.app.services import order_metrics
    from backend.app.services.mcp_reads import prints_aggregate
    from backend.app.services.statistics import aggregate

    printer = await printer_factory()
    await _farm(db_session, printer.id)
    archive = await _print(archive_factory, printer.id)
    await _write(db_session, archive)
    stored = await _archive(db_session, archive.id)

    order = order_metrics.project_figures(
        SimpleNamespace(
            archives=[stored],
            lines=[],
            procurement_by_part={},
            project=SimpleNamespace(price=None),
            queued_by_line={},
            queued_unfiled=0,
        ),
        {},
        [],
    )
    assert order.total_wear_cost == pytest.approx(6.05, abs=0.01)
    stats = await aggregate.collect(db_session, tz=ZoneInfo("UTC"), date_from=None, date_to=None, user_id=None)
    assert stats["records"]["costliest"]["wear_cost"] == pytest.approx(6.05)
    mcp = dict(prints_aggregate.METRICS)["wear_cost"]
    assert await db_session.scalar(select(mcp).where(PrintArchive.id == archive.id)) == pytest.approx(6.05)


# -- the rows and a retirement under one lock ---------------------------------------------


@pytest.mark.parametrize("dialect", ["sqlite", "postgres"])
async def test_rows_and_retire_share_locks(tmp_path, monkeypatch, dialect):
    """A retirement's remainder and a print's row of one instance, in two sessions at once, never
    together take more than the residual: whichever comes second reads what the first wrote."""
    from backend.app.core.database import Base, configure_sqlite_connection, import_all_models
    from backend.app.models.printer import Printer
    from backend.app.services import asset_usage

    import_all_models()
    admin = None
    schema = "wear_rows_test_" + uuid.uuid4().hex
    if dialect == "postgres":
        url = os.environ.get("TEST_POSTGRES_URL")
        if not url:
            pytest.skip("TEST_POSTGRES_URL not set; requires a disposable test server")
        url = _async_url(url)
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wear.db').as_posix()}")
        event.listen(engine.sync_engine, "connect", configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(Settings(key="extended_maintenance_enabled", value="true"))
            printer = Printer(name="P", serial_number="WEARLOCK1", ip_address="192.0.2.1", access_code="x")
            db.add(printer)
            await db.commit()
            ams = await _item(db, "AMS", kind="ams", basis="grams")
            unit = await _install(db, ams, printer_id=printer.id, ams_unit=0)
            await _commission(db, unit, price=300, life=3000)
            start = _now() + timedelta(seconds=1)
            archive = PrintArchive(
                printer_id=printer.id,
                filename="f.3mf",
                file_path="",
                file_size=1,
                status="completed",
                started_at=start,
                completed_at=start + timedelta(hours=1),
                filament_used_grams=40.0,
                wear_stamped=True,
                wear_hours=1.0,
            )
            db.add(archive)
            await db.commit()
            installation = await db.scalar(
                select(SparePartInstallation.id).where(
                    SparePartInstallation.instance_id == unit, SparePartInstallation.removed_at.is_(None)
                )
            )

        # The first reader of the instance's counter holds still after it read: a writer that did not
        # lock first would decide on a counter the other is about to move.
        original = asset_usage.usage_of
        armed = {"on": True}

        async def slow_usage(db, ids):
            usage = await original(db, ids)
            if armed["on"]:
                armed["on"] = False
                await asyncio.sleep(0.6)
            return usage

        monkeypatch.setattr(asset_usage, "usage_of", slow_usage)

        async def rows():
            async with sessions() as db:
                await wear_cost.write_rows(
                    db, archive.id, printer_id=printer.id, feeds=UNIT0, record_holds=lambda: True
                )
                await db.commit()

        async def retire():
            await asyncio.sleep(0.1)
            async with sessions() as db:
                await spare_parts_stock.remove(
                    db, installation, Destination(kind="retired", reason="worn", as_loss=True), performer=NOBODY
                )
                await db.commit()

        await asyncio.gather(rows(), retire())

        async with sessions() as db:
            row = await db.scalar(select(PrintWearRow).where(PrintWearRow.archive_id == archive.id))
            remainder = await db.scalar(
                select(SparePartActLine.value_amount).where(
                    SparePartActLine.instance_id == unit, SparePartActLine.value_state == "loss"
                )
            )
        assert row is not None
        assert (row.amount or 0.0) + (remainder or 0.0) == pytest.approx(300.0)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()


@pytest.mark.parametrize("dialect", ["sqlite", "postgres"])
async def test_a_basis_change_waits_for_a_print_row_in_flight(tmp_path, monkeypatch, dialect):
    """A group's basis change and a print's row of one of its instances, at once: the change reads
    the row the print wrote and is refused -- never two bases in one counter."""
    from backend.app.core.database import Base, configure_sqlite_connection, import_all_models
    from backend.app.models.printer import Printer
    from backend.app.models.spare_parts import SparePartGroup, SparePartItem
    from backend.app.services import asset_usage
    from backend.app.services.spare_parts_catalog import CatalogRefusal

    import_all_models()
    admin = None
    schema = "wear_basis_test_" + uuid.uuid4().hex
    if dialect == "postgres":
        url = os.environ.get("TEST_POSTGRES_URL")
        if not url:
            pytest.skip("TEST_POSTGRES_URL not set; requires a disposable test server")
        url = _async_url(url)
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'basis.db').as_posix()}")
        event.listen(engine.sync_engine, "connect", configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(Settings(key="extended_maintenance_enabled", value="true"))
            printer = Printer(name="P", serial_number="WEARBASIS1", ip_address="192.0.2.1", access_code="x")
            db.add(printer)
            await db.commit()
            ams = await _item(db, "AMS", kind="ams", basis="grams")
            await _install(db, ams, printer_id=printer.id, ams_unit=0)
            group_id = await db.scalar(select(SparePartItem.group_id).where(SparePartItem.id == ams))
            start = _now() + timedelta(seconds=1)
            archive = PrintArchive(
                printer_id=printer.id,
                filename="f.3mf",
                file_path="",
                file_size=1,
                status="completed",
                started_at=start,
                completed_at=start + timedelta(hours=1),
                filament_used_grams=40.0,
                wear_stamped=True,
                wear_hours=1.0,
            )
            db.add(archive)
            await db.commit()

        # The print's writer holds still after its locks and its read: the basis change comes then.
        original = asset_usage.usage_of
        armed = {"on": True}

        async def slow_usage(db, ids):
            usage = await original(db, ids)
            if armed["on"]:
                armed["on"] = False
                await asyncio.sleep(0.6)
            return usage

        monkeypatch.setattr(asset_usage, "usage_of", slow_usage)

        async def rows():
            async with sessions() as db:
                await wear_cost.write_rows(
                    db, archive.id, printer_id=printer.id, feeds=UNIT0, record_holds=lambda: True
                )
                await db.commit()

        async def change():
            await asyncio.sleep(0.1)
            async with sessions() as db:
                group = await db.get(SparePartGroup, group_id)
                try:
                    await spare_parts_catalog.edit_group(db, group, wear_basis="hours")
                    await db.commit()
                    return "changed"
                except CatalogRefusal as exc:
                    await db.rollback()
                    return exc.code

        _, outcome = await asyncio.gather(rows(), change())

        assert outcome == "wear_basis_in_use"
        async with sessions() as db:
            assert await db.scalar(select(SparePartGroup.wear_basis).where(SparePartGroup.id == group_id)) == "grams"
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
