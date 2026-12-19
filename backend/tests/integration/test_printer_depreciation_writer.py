"""A printer's valuations: commission, revaluation, deletion of the newest (spec printer-depreciation)."""

import pytest
from sqlalchemy import select

from backend.app.models.asset_valuation import AssetValuation
from backend.app.services import asset_valuations, printer_hours
from backend.app.services.asset_valuations import Subject, ValuationRefusal
from backend.app.services.maintenance_reset import NOBODY

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

HOUR = 3600


async def _printer(printer_factory, db_session, *, runtime_hours: float = 2, offset: float = 0):
    printer = await printer_factory()
    printer.runtime_seconds = int(runtime_hours * HOUR)
    printer.print_hours_offset = offset
    await db_session.commit()
    return printer


async def _commission(db, printer, **kwargs):
    values = {"new_price": 10000, "full_life": 10000, "worked": None, "paid_price": None, "note": None}
    values.update(kwargs)
    row = await asset_valuations.commission(db, Subject.printer(printer.id), performer=NOBODY, **values)
    await db.commit()
    return row


async def _total_hours(printer) -> float:
    return printer.runtime_seconds / HOUR + (printer.print_hours_offset or 0)


async def test_commission_anchors_at_the_runtime_counter(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    row = await _commission(db_session, printer)
    assert (row.kind, row.anchor, row.hours_at) == ("commission", 2.0, 2.0)
    assert (row.new_price, row.full_life, row.paid_price) == (10000, 10000, None)
    assert (row.residual_value, row.remaining_life) == pytest.approx((9998, 9998))


async def test_commission_with_more_worked_hours_sets_the_printer_hours(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    row = await _commission(db_session, printer, worked=3600)
    await db_session.refresh(printer)
    assert await _total_hours(printer) == pytest.approx(3600)
    assert printer.print_hours_offset == pytest.approx(3598)
    assert row.anchor == 2.0
    assert row.hours_at == pytest.approx(3600)
    assert (row.residual_value, row.remaining_life) == pytest.approx((6400, 6400))


async def test_worked_hours_below_the_counter_are_refused(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session, runtime_hours=4000)
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.commission(
            db_session,
            Subject.printer(printer.id),
            new_price=10000,
            full_life=10000,
            worked=3600,
            paid_price=None,
            note=None,
            performer=NOBODY,
        )
    assert (refused.value.code, refused.value.status) == ("worked_below_counter", 422)


async def test_worked_hours_default_to_the_printer_hours(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session, runtime_hours=2, offset=3598)
    row = await _commission(db_session, printer)
    assert row.hours_at == pytest.approx(3600)
    assert row.remaining_life == pytest.approx(6400)
    await db_session.refresh(printer)
    assert printer.print_hours_offset == pytest.approx(3598)


async def test_a_printer_is_commissioned_once(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    await _commission(db_session, printer)
    with pytest.raises(ValuationRefusal) as refused:
        await _commission(db_session, printer)
    assert (refused.value.code, refused.value.status) == ("already_commissioned", 409)


async def test_worked_beyond_life_commissions_fully_depreciated(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    row = await _commission(db_session, printer, worked=12000, paid_price=3000)
    assert (row.residual_value, row.remaining_life) == (0, 0)
    assert row.paid_price == 3000


async def test_revalue_needs_a_commission(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.revalue(
            db_session, Subject.printer(printer.id), residual_value=100, remaining_life=100, note=None, performer=NOBODY
        )
    assert (refused.value.code, refused.value.status) == ("not_commissioned", 409)


async def test_revalue_writes_a_new_anchor(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    await _commission(db_session, printer)
    printer.runtime_seconds = 10 * HOUR
    await db_session.commit()
    row = await asset_valuations.revalue(
        db_session,
        Subject.printer(printer.id),
        residual_value=5000,
        remaining_life=2000,
        note="new hotend",
        performer=NOBODY,
    )
    await db_session.commit()
    assert (row.kind, row.anchor, row.residual_value, row.remaining_life, row.note) == (
        "revaluation",
        10.0,
        5000,
        2000,
        "new hotend",
    )
    assert (row.new_price, row.full_life) == (None, None)
    assert [v.id for v in await asset_valuations.valuations(db_session, Subject.printer(printer.id))][-1] == row.id


async def test_residual_without_life_is_refused(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    await _commission(db_session, printer)
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.revalue(
            db_session, Subject.printer(printer.id), residual_value=100, remaining_life=0, note=None, performer=NOBODY
        )
    assert (refused.value.code, refused.value.status) == ("residual_without_life", 422)


async def test_only_the_latest_valuation_is_deleted(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    first = await _commission(db_session, printer)
    second = await asset_valuations.revalue(
        db_session, Subject.printer(printer.id), residual_value=1, remaining_life=1, note=None, performer=NOBODY
    )
    await db_session.commit()
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.delete_latest(db_session, Subject.printer(printer.id), first.id)
    assert (refused.value.code, refused.value.status) == ("not_latest_valuation", 409)
    await asset_valuations.delete_latest(db_session, Subject.printer(printer.id), second.id)
    await db_session.commit()
    assert [v.id for v in await asset_valuations.valuations(db_session, Subject.printer(printer.id))] == [first.id]


async def test_a_valuation_of_another_printer_is_not_deleted(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    other = await _printer(printer_factory, db_session)
    row = await _commission(db_session, other)
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.delete_latest(db_session, Subject.printer(printer.id), row.id)
    assert refused.value.code == "not_latest_valuation"


async def test_deleting_the_commission_leaves_the_printer_hours(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    row = await _commission(db_session, printer, worked=3600)
    await asset_valuations.delete_latest(db_session, Subject.printer(printer.id), row.id)
    await db_session.commit()
    await db_session.refresh(printer)
    assert await _total_hours(printer) == pytest.approx(3600)
    assert await asset_valuations.valuations(db_session, Subject.printer(printer.id)) == []


async def test_an_hours_edit_does_not_move_the_residual(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    row = await _commission(db_session, printer, worked=3600)
    before = asset_valuations.standing_at(row, printer.runtime_seconds / 3600)
    await printer_hours.set_offset(db_session, printer, 100)
    await db_session.commit()
    (latest,) = await asset_valuations.valuations(db_session, Subject.printer(printer.id))
    assert asset_valuations.standing_at(latest, printer.runtime_seconds / 3600) == before


async def test_forget_printer_removes_its_valuations(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    other = await _printer(printer_factory, db_session)
    await _commission(db_session, printer)
    await _commission(db_session, other)
    await asset_valuations.forget_printer(db_session, printer.id)
    await db_session.commit()
    left = (await db_session.execute(select(AssetValuation.printer_id))).scalars().all()
    assert left == [other.id]


async def test_the_worked_hours_are_set_from_the_counter_read_under_the_lock(db_session, printer_factory):
    # The runtime tracker ticked after the route loaded the printer: the hours still come out
    # exactly as entered (final review, item 11).
    from sqlalchemy import update

    from backend.app.models.printer import Printer

    printer = await _printer(printer_factory, db_session, runtime_hours=2)
    await db_session.execute(
        update(Printer)
        .where(Printer.id == printer.id)
        .values(runtime_seconds=3 * HOUR)
        .execution_options(synchronize_session=False)
    )
    row = await _commission(db_session, printer, worked=3600)

    offset = await db_session.scalar(select(Printer.print_hours_offset).where(Printer.id == printer.id))
    assert row.anchor == 3.0
    assert 3 + offset == pytest.approx(3600)
