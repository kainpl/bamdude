"""Reminders at 10 % of life and at its end, and «потрібна дія» (spec equipment-wear §6).

``life_reminders.rows`` reads where every printer, accessory and part stands against its life: a
valuation's units (never its money -- a gift still wears), else an instance's counter against its
item's life. ``check`` announces a level that rose since the stored notice through the maintenance
notification, once per crossing, and clears a level that fell without a word; accessories and parts
only with extended maintenance on. A price left waiting on a carrier, or a separate item installed
new without a life, is one inbox notice for its act line.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, update

from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.models.spare_parts import SparePartGroup, SparePartItem
from backend.app.models.spare_parts_stock import SparePartInstallation, SparePartInstance
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import (
    asset_valuations,
    life_reminders,
    notification_service as notification_module,
    spare_parts_catalog,
    spare_parts_stock,
)
from backend.app.services.asset_valuations import Subject
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.notification_service import notification_service
from backend.app.services.spare_parts_stock import ReceiptLine
from backend.tests.integration.swap_terminal_support import complete, make_rig  # noqa: F401
from backend.tests.unit.services.test_terminal_queue_repair import telemetry  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
async def _extended_maintenance(db_session):
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db_session.commit()


@pytest.fixture
def announced(monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(notification_service, "on_maintenance_due", sent)
    return sent


async def _runtime(db, printer_id: int, hours: float) -> None:
    await db.execute(update(Printer).where(Printer.id == printer_id).values(runtime_seconds=int(hours * 3600)))
    await db.commit()


async def _commissioned_printer(db, printer_factory, *, life: float = 100, price: float = 1000):
    printer = await printer_factory()
    await asset_valuations.commission(
        db,
        Subject.printer(printer.id),
        new_price=price,
        full_life=life,
        worked=0,
        paid_price=price,
        note=None,
        performer=NOBODY,
    )
    await db.commit()
    return printer


async def _item(db, name: str, *, kind: str, basis: str, life: float | None = None, separately=False) -> int:
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs", installable=True, characteristics=[], kind=kind, wear_basis=basis
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    if life is not None or separately:
        await spare_parts_catalog.edit_item(db, item, life_units=life, depreciate_separately=separately)
    await db.commit()
    return item.id


async def _installed(db, item_id: int, printer_id: int, *, price: float = 0.0, used: float = 0.0) -> int:
    await spare_parts_stock.receive(db, [ReceiptLine(item_id, 1, price)], performer=NOBODY)
    await spare_parts_stock.install(
        db,
        printer_id=printer_id,
        item_id=item_id,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
    )
    await db.commit()
    instance_id = await db.scalar(
        select(SparePartInstallation.instance_id)
        .join(SparePartInstance, SparePartInstance.id == SparePartInstallation.instance_id)
        .where(SparePartInstance.item_id == item_id, SparePartInstallation.removed_at.is_(None))
    )
    await _used(db, instance_id, used)
    return instance_id


async def _used(db, instance_id: int, used: float) -> None:
    """The instance's counter, as a seed in its group's basis (what a print's rows would add)."""
    basis = await db.scalar(
        select(SparePartGroup.wear_basis)
        .join(SparePartItem, SparePartItem.group_id == SparePartGroup.id)
        .join(SparePartInstance, SparePartInstance.item_id == SparePartItem.id)
        .where(SparePartInstance.id == instance_id)
    )
    await db.execute(
        update(SparePartInstance).where(SparePartInstance.id == instance_id).values(usage_seed=used, usage_basis=basis)
    )
    await db.commit()


def _sent_items(sent: AsyncMock) -> list[list[dict]]:
    return [call.args[2] for call in sent.await_args_list]


async def test_printer_soon_at_ten_percent_and_due_at_the_end(db_session, printer_factory, announced):
    printer = await _commissioned_printer(db_session, printer_factory)

    await _runtime(db_session, printer.id, 89)
    await life_reminders.check(printer.id)
    assert announced.await_count == 0

    await _runtime(db_session, printer.id, 91)
    await life_reminders.check(printer.id)
    await life_reminders.check(printer.id)  # one notification per crossing
    assert _sent_items(announced) == [[{"name": printer.name, "is_due": False}]]

    await _runtime(db_session, printer.id, 100)
    await life_reminders.check(printer.id)
    assert _sent_items(announced)[-1] == [{"name": printer.name, "is_due": True}]
    assert announced.await_count == 2
    assert (await db_session.get(Printer, printer.id, populate_existing=True)).life_notice == "due"


async def test_accessory_with_a_valuation_and_part_without_one(db_session, printer_factory, announced):
    printer = await printer_factory()
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints", separately=True)
    nozzle = await _item(db_session, "Nozzle", kind="part", basis="prints", life=50)
    accessory = await _installed(db_session, filters, printer.id)
    await asset_valuations.commission(
        db_session,
        Subject.instance(accessory),
        new_price=200,
        full_life=100,
        worked=0,
        paid_price=200,
        note=None,
        performer=NOBODY,
    )
    await db_session.commit()
    await _used(db_session, accessory, 95)
    part = await _installed(db_session, nozzle, printer.id, used=50)

    await life_reminders.check(printer.id)

    (items,) = _sent_items(announced)
    assert sorted(entry["is_due"] for entry in items) == [False, True]
    rows = {row.subject: row for row in await life_reminders.rows(db_session, None)}
    assert (rows[Subject.instance(accessory)].level, rows[Subject.instance(accessory)].left) == ("soon", 5)
    assert (rows[Subject.instance(part)].level, rows[Subject.instance(part)].used) == ("due", 50)
    notices = {
        instance.id: instance.life_notice
        for instance in (await db_session.execute(select(SparePartInstance).execution_options(populate_existing=True)))
        .scalars()
        .all()
    }
    assert (notices[accessory], notices[part]) == ("soon", "due")


async def test_a_revaluation_that_lifts_life_clears_without_a_message(db_session, printer_factory, announced):
    printer = await _commissioned_printer(db_session, printer_factory)
    await _runtime(db_session, printer.id, 95)
    await life_reminders.check(printer.id)
    assert announced.await_count == 1

    await asset_valuations.revalue(
        db_session, Subject.printer(printer.id), residual_value=300, remaining_life=500, note=None, performer=NOBODY
    )
    await db_session.commit()
    await life_reminders.check(printer.id)

    assert announced.await_count == 1
    assert (await db_session.get(Printer, printer.id, populate_existing=True)).life_notice is None


async def test_a_printer_whose_valuation_is_gone_has_no_notice_left(db_session, printer_factory, announced):
    """Its only valuation deleted, the printer counts no life: the old notice goes, so a new
    valuation that reaches its end reminds again."""
    from backend.app.models.asset_valuation import AssetValuation

    printer = await _commissioned_printer(db_session, printer_factory)
    printer_id = printer.id
    await _runtime(db_session, printer_id, 95)
    await life_reminders.check(printer_id)
    assert (await db_session.get(Printer, printer_id, populate_existing=True)).life_notice == "soon"

    latest = await db_session.scalar(select(AssetValuation.id).where(AssetValuation.printer_id == printer_id))
    await asset_valuations.delete_latest(db_session, Subject.printer(printer_id), latest)
    await db_session.commit()
    await life_reminders.check(printer_id)

    assert (await db_session.get(Printer, printer_id, populate_existing=True)).life_notice is None


async def test_a_valuation_priced_zero_with_life_left_is_ok(db_session, printer_factory, announced):
    printer = await _commissioned_printer(db_session, printer_factory, price=0)
    await _runtime(db_session, printer.id, 10)

    await life_reminders.check(printer.id)

    (row,) = [row for row in await life_reminders.rows(db_session, None) if row.subject == Subject.printer(printer.id)]
    assert (row.level, row.left) == ("ok", 90)
    assert announced.await_count == 0


async def test_switch_off_reminds_of_the_printer_only(db_session, printer_factory, announced):
    printer = await _commissioned_printer(db_session, printer_factory)
    nozzle = await _item(db_session, "Nozzle", kind="part", basis="prints", life=50)
    await _installed(db_session, nozzle, printer.id, used=50)
    await _runtime(db_session, printer.id, 100)
    await db_session.execute(
        update(Settings).where(Settings.key == "extended_maintenance_enabled").values(value="false")
    )
    await db_session.commit()

    await life_reminders.check(printer.id)

    assert _sent_items(announced) == [[{"name": printer.name, "is_due": True}]]


async def test_the_rows_keep_to_the_callers_printers(db_session, printer_factory):
    mine = await _commissioned_printer(db_session, printer_factory)
    theirs = await _commissioned_printer(db_session, printer_factory)

    subjects = {row.subject for row in await life_reminders.rows(db_session, frozenset({mine.id}))}

    assert Subject.printer(mine.id) in subjects and Subject.printer(theirs.id) not in subjects


async def test_an_archived_printer_and_what_stands_on_it_are_left_out(db_session, printer_factory):
    """«Service life» lists the farm's working equipment: an archived printer is retired, and so are
    the accessories and parts on it; a part on the shelf still shows."""
    kept = await _commissioned_printer(db_session, printer_factory)
    retired = await _commissioned_printer(db_session, printer_factory)
    on_kept = await _installed(db_session, await _item(db_session, "Nozzle", kind="part", basis="prints"), kept.id)
    on_retired = await _installed(
        db_session, await _item(db_session, "Hotend", kind="part", basis="prints"), retired.id
    )
    await db_session.execute(update(Printer).where(Printer.id == retired.id).values(archived=True))
    await db_session.commit()

    subjects = {row.subject for row in await life_reminders.rows(db_session, None)}

    assert {Subject.printer(kept.id), Subject.instance(on_kept)} <= subjects
    assert Subject.printer(retired.id) not in subjects
    assert Subject.instance(on_retired) not in subjects


async def test_a_pending_price_is_one_inbox_notice(db_session, printer_factory, monkeypatch):
    monkeypatch.setattr(notification_module, "_internal_templates_ready", True)
    from backend.app.services.locale_updater import _update_notification_templates

    await _update_notification_templates(db_session, "en")  # the startup reconcile writes the template
    db_session.add(User(username="boss", role="admin", is_active=True, groups=[]))
    await db_session.commit()
    printer = await printer_factory()  # never commissioned: a price has no life to go to
    plate = await _item(db_session, "Plate", kind="part", basis="prints")
    await spare_parts_stock.receive(db_session, [ReceiptLine(plate, 1, 12.0)], performer=NOBODY)
    await spare_parts_stock.install(  # automatic, as a module report installs
        db_session,
        printer_id=printer.id,
        item_id=plate,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=spare_parts_stock.BAMDUDE,
    )
    lines = spare_parts_stock.needs_action_noted(db_session)
    await db_session.commit()
    assert len(lines) == 1

    await life_reminders.announce_needs_action(lines)
    await life_reminders.announce_needs_action(lines)  # once per act line

    notices = (
        (
            await db_session.execute(
                select(UserNotification).where(UserNotification.event_type == "equipment_needs_action")
            )
        )
        .scalars()
        .all()
    )
    assert len(notices) == 1
    assert notices[0].title == "Needs action: Plate Bambu"  # the item's name: group and manufacturer
    assert "12.00" in notices[0].message and printer.name in notices[0].message
    (row,) = [row for row in await life_reminders.rows(db_session, None) if row.subject == Subject.printer(printer.id)]
    assert (row.needs_action, row.pending_amount) == (True, 12)


async def test_a_separate_item_without_life_needs_action(db_session, printer_factory):
    printer = await printer_factory()
    hotend = await _item(db_session, "Hotend", kind="part", basis="hours", separately=True)
    await spare_parts_stock.receive(db_session, [ReceiptLine(hotend, 1, 40.0)], performer=NOBODY)
    await spare_parts_stock.receive(db_session, [ReceiptLine(hotend, 1, 40.0)], performer=NOBODY)
    await spare_parts_stock.install(  # a person: the form asked for the life, nothing waits (§4)
        db_session,
        printer_id=printer.id,
        item_id=hotend,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
    )
    assert spare_parts_stock.needs_action_noted(db_session) == []
    await spare_parts_stock.install(  # automatic, as a module report installs
        db_session,
        printer_id=printer.id,
        item_id=hotend,
        instance_id=None,
        place="second",
        downtime_record_id=None,
        performer=spare_parts_stock.BAMDUDE,
    )
    assert len(spare_parts_stock.needs_action_noted(db_session)) == 1
    assert spare_parts_stock.needs_action_noted(db_session) == []  # taken once
    await db_session.commit()

    rows = [row for row in await life_reminders.rows(db_session, None) if row.subject.instance_id is not None]
    # The mark on the life list is the state (a separate part with no life), whoever installed it;
    # only the automatic install is announced.
    assert [(row.needs_action, row.level) for row in rows] == [(True, "ok"), (True, "ok")]
    count = await db_session.scalar(select(func.count()).select_from(UserNotification))
    assert count == 0


async def test_a_persons_install_announces_no_needs_action(async_client, db_session, printer_factory, monkeypatch):
    """A person installing onto a printer without life was warned by the form; nothing waits and
    nobody is told (spec §4)."""
    announce = AsyncMock()
    monkeypatch.setattr(life_reminders, "announce_needs_action", announce)
    printer = await printer_factory()
    plate = await _item(db_session, "Plate", kind="part", basis="prints")
    await spare_parts_stock.receive(db_session, [ReceiptLine(plate, 1, 12.0)], performer=NOBODY)
    await db_session.commit()

    response = await async_client.post(
        "/api/v1/spare-parts/installations", json={"printer_id": printer.id, "item_id": plate}
    )

    assert response.status_code == 200, response.text
    announce.assert_not_awaited()


async def test_a_module_report_announces_after_its_commit(db_session, printer_factory, monkeypatch):
    from backend.app.services import accessory_reports
    from backend.app.services.bambu_mqtt import ModuleReport, ReportedModule

    announce = AsyncMock()
    monkeypatch.setattr(life_reminders, "announce_needs_action", announce)
    printer = await printer_factory()  # never commissioned: the AMS's price waits on it
    ams = await _item(db_session, "AMS", kind="ams", basis="grams")
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300.0, serials=("AMS-9",))], performer=NOBODY)
    await db_session.commit()

    await accessory_reports.on_report(
        printer.id, ModuleReport(modules=(ReportedModule(name="ams/0", serial="AMS-9", ams_unit=0),)), 0
    )
    accessory_reports.forget(printer.id)

    (lines,) = [call.args[0] for call in announce.await_args_list]
    assert len(lines) == 1


async def test_a_finished_print_checks_the_printers_life(make_rig, monkeypatch):
    from backend.tests.integration.test_wear_cost_stamping import _a_run

    checked = AsyncMock()
    monkeypatch.setattr(life_reminders, "check", checked)
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    await _a_run(rig)

    await complete(rig)

    assert [call.args[0] for call in checked.await_args_list] == [rig.printer_id]
