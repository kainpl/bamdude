"""Accessories with a serial follow the printer's module report (spec equipment-wear §2).

Only the answer to a ``get_version`` BamDude asked installs and removes: an instance whose serial
the report names and that stands elsewhere is removed there and installed here, by name (a new one
with its own batch's price); one standing here under another unit gets the unit without an act; one
this printer named while it stood here and that the report no longer names goes back to stock as
used -- unless a module was named without a serial. Two printers' reports naming one serial move
nothing and mark both; a retired or unknown serial is «unaccounted». Nothing with the switch off,
nothing for a printer record that is gone.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from backend.app.models.settings import Settings
from backend.app.models.spare_parts_stock import (
    SparePartAct,
    SparePartActLine,
    SparePartInstallation,
    SparePartInstance,
)
from backend.app.services import accessory_reports, asset_valuations, spare_parts_catalog, spare_parts_stock
from backend.app.services.asset_valuations import Subject
from backend.app.services.bambu_mqtt import ModuleReport, ReportedModule
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import Destination, ReceiptLine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
async def _extended_maintenance(db_session):
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db_session.commit()
    yield
    for printer_id in list(accessory_reports._named):
        accessory_reports.forget(printer_id)


async def _ams_item(db, *, price: float = 300.0, serials=("AMS-1",)) -> int:
    group = await spare_parts_catalog.create_group(
        db, name="AMS", unit="pcs", installable=True, characteristics=[], kind="ams", wear_basis="grams"
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    await spare_parts_catalog.edit_item(db, item, life_units=3000, depreciate_separately=True)
    await db.commit()
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, len(serials), price, serials=serials)], performer=NOBODY)
    await db.commit()
    return item.id


async def _instance(db, serial: str) -> SparePartInstance:
    return await db.scalar(
        select(SparePartInstance).where(SparePartInstance.serial == serial).execution_options(populate_existing=True)
    )


async def _current(db, instance_id: int) -> SparePartInstallation | None:
    return await db.scalar(
        select(SparePartInstallation)
        .where(SparePartInstallation.instance_id == instance_id, SparePartInstallation.removed_at.is_(None))
        .execution_options(populate_existing=True)
    )


def _report(*modules: tuple[str, str | None]) -> ModuleReport:
    """``(module name, serial)`` pairs; an AMS name gives its unit as the client does."""
    from backend.app.services.bambu_mqtt import _module_ams_unit

    return ModuleReport(
        modules=tuple(
            ReportedModule(name=name, serial=serial, ams_unit=_module_ams_unit(name)) for name, serial in modules
        )
    )


async def _apply(db, printer_id: int, report: ModuleReport, *, holds: bool = True, contested=frozenset()):
    outcome = await spare_parts_stock.report_apply(
        db, printer_id=printer_id, report=report, record_holds=lambda: holds, contested=contested
    )
    await db.commit()
    return outcome


async def _acts(db) -> list[SparePartAct]:
    return list((await db.execute(select(SparePartAct).order_by(SparePartAct.id))).scalars())


async def test_report_installs_new_ams_by_serial(db_session, printer_factory):
    printer = await printer_factory()
    item = await _ams_item(db_session, serials=("AMS-OLD", "AMS-NEW"))

    await _apply(db_session, printer.id, _report(("n3f/1", "AMS-NEW")))

    new = await _instance(db_session, "AMS-NEW")
    installation = await _current(db_session, new.id)
    assert (new.state, new.serial_reported) == ("installed", True)
    assert (installation.printer_id, installation.ams_unit, installation.reported_here) == (printer.id, 1, True)
    assert (await _instance(db_session, "AMS-OLD")).state == "new"  # by name, not oldest first
    act = (await _acts(db_session))[-1]
    assert (act.kind, act.created_by_name) == ("install", "BamDude")
    line = await db_session.scalar(select(SparePartActLine).where(SparePartActLine.act_id == act.id))
    assert (line.item_id, line.amount) == (item, -300)
    # Its price is routed as a person's install routes it: a separate item commissions itself.
    valuation = (await asset_valuations.valuations(db_session, Subject.instance(new.id)))[-1]
    assert valuation.new_price == 300


async def test_report_moves_ams_between_printers(db_session, printer_factory):
    first = await printer_factory(name="A")
    second = await printer_factory(name="B")
    await _ams_item(db_session)
    await _apply(db_session, first.id, _report(("ams/0", "AMS-1")))
    ams = await _instance(db_session, "AMS-1")
    before = await _current(db_session, ams.id)

    # A is offline: B's report names the unit -- it is on B now.
    await _apply(db_session, second.id, _report(("ams/2", "AMS-1")))

    old = await db_session.get(SparePartInstallation, before.id, populate_existing=True)
    assert old.removed_at is not None and old.removal_code == "reported_elsewhere"
    now = await _current(db_session, ams.id)
    assert (now.printer_id, now.ams_unit, now.reported_here) == (second.id, 2, True)
    kinds = [act.kind for act in await _acts(db_session)]
    assert kinds[-2:] == ["return", "install"]


async def test_stale_status_sn_moves_nothing(db_session, printer_factory):
    """The status's ``sn`` and the version cache survive a moved AMS: only a report moves it."""
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    printer = await printer_factory()
    await _ams_item(db_session)
    reports: list = []
    client = BambuMQTTClient("192.168.1.2", "PRINTER", "12345678", on_module_report=reports.append)
    client.state.raw_data["ams"] = [{"id": "0", "sn": "AMS-1", "tray": []}]
    client._handle_version_info({"command": "get_version", "module": [{"name": "ams/0", "sn": "AMS-1"}]})

    assert reports == []
    assert (await _instance(db_session, "AMS-1")).state == "new"
    assert [act.kind for act in await _acts(db_session)] == ["receipt"]
    assert printer.id  # the printer exists; nothing reached the stock


async def test_conflict_two_reports(db_session, printer_factory):
    first = await printer_factory(name="A")
    second = await printer_factory(name="B")
    await _ams_item(db_session)
    life = 0

    await accessory_reports.on_report(first.id, _report(("ams/0", "AMS-1")), life)
    ams = await _instance(db_session, "AMS-1")
    assert (await _current(db_session, ams.id)).printer_id == first.id

    await accessory_reports.on_report(second.id, _report(("ams/1", "AMS-1")), life)
    assert (await _current(db_session, ams.id)).printer_id == first.id  # nothing moves
    assert accessory_reports.marks(first.id).conflicts == ["AMS-1"]
    assert accessory_reports.marks(second.id).conflicts == ["AMS-1"]

    # A's next report no longer names it: the conflict ends; one miss removes nothing yet, and B's
    # next report moves it over.
    await accessory_reports.on_report(first.id, _report(), life)
    assert (await _current(db_session, ams.id)).printer_id == first.id
    assert accessory_reports.marks(first.id).conflicts == []
    assert accessory_reports.marks(second.id).conflicts == []

    await accessory_reports.on_report(second.id, _report(("ams/1", "AMS-1")), life)
    now = await _current(db_session, ams.id)
    assert (now.printer_id, now.ams_unit) == (second.id, 1)


async def test_a_conflict_asks_the_other_printer_again(db_session, printer_factory, monkeypatch):
    """A serial two reports name waits for one of them to stop: the other printer is asked for a
    fresh report at once, not at its next interval."""
    from backend.app.services.printer_manager import printer_manager

    first = await printer_factory(name="A")
    second = await printer_factory(name="B")
    await _ams_item(db_session)
    asked: list[int] = []

    class _Client:
        def __init__(self, printer_id):
            self.printer_id = printer_id

        def request_version(self):
            asked.append(self.printer_id)

    monkeypatch.setattr(printer_manager, "get_client", lambda printer_id: _Client(printer_id))
    await accessory_reports.on_report(first.id, _report(("ams/0", "AMS-1")), 0)
    assert asked == []

    await accessory_reports.on_report(second.id, _report(("ams/1", "AMS-1")), 0)

    assert asked == [first.id]


async def test_missing_from_report_removes(db_session, printer_factory):
    """Missing from two reports in a row -- one could be an answer given before the AMS came up."""
    printer = await printer_factory()
    await _ams_item(db_session)
    await accessory_reports.on_report(printer.id, _report(("ams/0", "AMS-1")), 0)
    ams = await _instance(db_session, "AMS-1")
    installation = await _current(db_session, ams.id)

    await accessory_reports.on_report(printer.id, _report(), 0)
    still = await db_session.get(SparePartInstallation, installation.id, populate_existing=True)
    assert still.removed_at is None

    await accessory_reports.on_report(printer.id, _report(), 0)
    accessory_reports.forget(printer.id)

    gone = await db_session.get(SparePartInstallation, installation.id, populate_existing=True)
    assert gone.removed_at is not None and gone.removal_code == "not_reported"
    assert (await _instance(db_session, "AMS-1")).state == "used"


async def test_an_incomplete_report_between_two_full_ones_moves_nothing(db_session, printer_factory):
    """The AMS missing from one answer and named again by the next: no act at all."""
    printer = await printer_factory()
    await _ams_item(db_session)
    await accessory_reports.on_report(printer.id, _report(("ams/0", "AMS-1")), 0)
    before = len(await _acts(db_session))

    await accessory_reports.on_report(printer.id, _report(), 0)
    await accessory_reports.on_report(printer.id, _report(("ams/0", "AMS-1")), 0)
    await accessory_reports.on_report(printer.id, _report(), 0)  # a single miss again
    accessory_reports.forget(printer.id)

    assert len(await _acts(db_session)) == before
    assert (await _current(db_session, (await _instance(db_session, "AMS-1")).id)) is not None


async def test_a_person_installed_unreported_accessory_stays(db_session, printer_factory):
    """Only an instance this printer named while it stood here goes when the report stops naming it."""
    printer = await printer_factory()
    item = await _ams_item(db_session)
    ams = await _instance(db_session, "AMS-1")
    await spare_parts_stock.install(
        db_session,
        printer_id=printer.id,
        item_id=item,
        instance_id=ams.id,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
    )
    await db_session.commit()

    await _apply(db_session, printer.id, _report())

    assert (await _current(db_session, ams.id)) is not None


async def test_module_without_serial_removes_nothing(db_session, printer_factory):
    printer = await printer_factory()
    await _ams_item(db_session)
    await _apply(db_session, printer.id, _report(("ams/0", "AMS-1")))
    ams = await _instance(db_session, "AMS-1")

    await _apply(db_session, printer.id, _report(("ams/0", None)))

    assert (await _current(db_session, ams.id)) is not None


async def test_retired_serial_is_unaccounted(db_session, printer_factory):
    printer = await printer_factory()
    await _ams_item(db_session)
    await _apply(db_session, printer.id, _report(("ams/0", "AMS-1")))
    ams = await _instance(db_session, "AMS-1")
    await spare_parts_stock.remove(
        db_session,
        (await _current(db_session, ams.id)).id,
        Destination(kind="retired", reason="broken"),
        performer=NOBODY,
    )
    await db_session.commit()

    outcome = await _apply(db_session, printer.id, _report(("ams/0", "AMS-1")))

    assert outcome.unaccounted == ("AMS-1",)
    assert (await db_session.get(SparePartInstance, ams.id, populate_existing=True)).state == "retired"


async def test_unknown_serial_is_unaccounted(db_session, printer_factory):
    printer = await printer_factory()
    await _ams_item(db_session)

    outcome = await _apply(db_session, printer.id, _report(("n3f/0", "NOBODY-KNOWS"), ("ahb", "HUB-9")))

    assert outcome.unaccounted == ("HUB-9", "NOBODY-KNOWS")
    assert [act.kind for act in await _acts(db_session)] == ["receipt"]


async def test_unit_swap_on_hub(db_session, printer_factory):
    """Two AMS of one type swap hub ports: each follows its serial, the units change without an act."""
    printer = await printer_factory()
    await _ams_item(db_session, serials=("AMS-1", "AMS-2"))
    await _apply(db_session, printer.id, _report(("n3f/0", "AMS-1"), ("n3f/1", "AMS-2")))
    acts = len(await _acts(db_session))

    outcome = await _apply(db_session, printer.id, _report(("n3f/0", "AMS-2"), ("n3f/1", "AMS-1")))

    one = await _current(db_session, (await _instance(db_session, "AMS-1")).id)
    two = await _current(db_session, (await _instance(db_session, "AMS-2")).id)
    assert (one.ams_unit, two.ams_unit) == (1, 0)
    assert len(await _acts(db_session)) == acts
    assert outcome.unaccounted == ()


async def test_reported_serial_case_and_spaces(db_session, printer_factory):
    printer = await printer_factory()
    await _ams_item(db_session, serials=("ams-1 ",))

    await _apply(db_session, printer.id, _report(("ams/0", " Ams-1")))

    ams = await _instance(db_session, "AMS-1")
    assert ams.state == "installed"


async def test_deleted_printer_report_writes_nothing(db_session, printer_factory):
    printer = await printer_factory()
    await _ams_item(db_session)

    outcome = await _apply(db_session, printer.id, _report(("ams/0", "AMS-1")), holds=False)

    assert not outcome.applied
    assert (await _instance(db_session, "AMS-1")).state == "new"
    assert [act.kind for act in await _acts(db_session)] == ["receipt"]


async def test_switch_off_report_does_nothing(db_session, printer_factory):
    printer = await printer_factory()
    await _ams_item(db_session)
    await db_session.execute(
        update(Settings).where(Settings.key == "extended_maintenance_enabled").values(value="false")
    )
    await db_session.commit()

    outcome = await _apply(db_session, printer.id, _report(("ams/0", "AMS-1"), ("ahb", "HUB-9")))

    assert (outcome.applied, outcome.unaccounted) == (False, ())
    assert (await _instance(db_session, "AMS-1")).state == "new"


async def test_a_disconnect_forgets_the_report(db_session, printer_factory):
    first = await printer_factory(name="A")
    second = await printer_factory(name="B")
    await _ams_item(db_session)
    await accessory_reports.on_report(first.id, _report(("ams/0", "AMS-1"), ("ahb", "HUB-9")), 0)
    await accessory_reports.on_report(second.id, _report(("ams/1", "AMS-1")), 0)
    assert accessory_reports.marks(second.id).conflicts == ["AMS-1"]
    assert accessory_reports.marks(first.id).unaccounted == ["HUB-9"]

    accessory_reports.forget(first.id)

    assert accessory_reports.marks(second.id).conflicts == []
    assert accessory_reports.marks(first.id) == accessory_reports.AccessoryMarks(conflicts=[], unaccounted=[])
