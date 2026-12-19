"""The equipment-wear API (spec equipment-wear §§2–6).

An instance's valuation (commission, revaluation, deletion of the latest) takes
``spare_parts:manage`` behind the extended-maintenance switch, as does discarding a waiting price;
the money preview of an installation says what the act will do with the price, from the same
functions the act uses; the life list carries every subject's standing; a printer's accessory
marks ride ``printers:read``. Refusals reach the client as ``{"error", "message"}``, in Ukrainian
for a request that names it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from backend.app.models.pending_carrier_price import PendingCarrierPrice
from backend.app.models.spare_parts_stock import SparePartActLine
from backend.app.services import accessory_reports
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture
from backend.tests.integration.test_spare_parts_stock_api import _person, _switch

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/spare-parts"
UK = {"X-BamDude-Language": "uk"}


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


async def _group(client, name: str, *, kind: str = "part", basis: str | None = "prints") -> dict:
    created = await client.post(
        f"{API}/groups",
        json={
            "name": name,
            "unit": "pcs",
            "installable": True,
            "characteristics": [],
            "kind": kind,
            "wear_basis": basis,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


async def _item(client, name: str, *, kind="part", basis="prints", life=None, separately=None) -> dict:
    group = await _group(client, name, kind=kind, basis=basis)
    created = await client.post(f"{API}/items", json={"group_id": group["id"], "manufacturer": "Bambu", "values": {}})
    assert created.status_code == 200, created.text
    item = created.json()["item"]
    patch = {k: v for k, v in {"life_units": life, "depreciate_separately": separately}.items() if v is not None}
    if patch:
        patched = await client.patch(f"{API}/items/{item['id']}", json=patch)
        assert patched.status_code == 200, patched.text
    return item


async def _receive(client, item_id: int, price: float, serials=()) -> None:
    response = await client.post(
        f"{API}/acts/receipt",
        json={
            "lines": [
                {"item_id": item_id, "quantity": max(1, len(serials)), "unit_price": price, "serials": list(serials)}
            ]
        },
    )
    assert response.status_code == 200, response.text


async def _install(client, item_id: int, printer_id: int) -> dict:
    response = await client.post(f"{API}/installations", json={"printer_id": printer_id, "item_id": item_id})
    assert response.status_code == 200, response.text
    return response.json()["acts"][-1]


async def _install_automatic(db, item_id: int, printer_id: int) -> None:
    """An installation as a printer's module report makes it: its price waits on a carrier without life."""
    from backend.app.services import spare_parts_stock

    await spare_parts_stock.install(
        db,
        printer_id=printer_id,
        item_id=item_id,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=spare_parts_stock.BAMDUDE,
    )
    spare_parts_stock.needs_action_noted(db)
    await db.commit()


async def _instance_of(client, printer_id: int, item_id: int | None = None) -> int:
    rows = (await client.get(f"{API}/installations?printer_id={printer_id}")).json()
    return next(row["instance_id"] for row in rows if item_id is None or row["item"]["id"] == item_id)


async def _commission_printer(client, printer_id: int) -> None:
    response = await client.post(
        f"/api/v1/printers/{printer_id}/depreciation/commission", json={"new_price": 1000, "full_life_hours": 5000}
    )
    assert response.status_code == 200, response.text


# -- an instance's valuation ----------------------------------------------------------------


async def test_an_instance_is_commissioned_revalued_and_its_latest_deleted(async_client, on, printer_factory):
    printer = await printer_factory()
    filters = await _item(async_client, "Filter", kind="accessory", basis="prints")
    await _receive(async_client, filters["id"], 0)
    await _install(async_client, filters["id"], printer.id)
    instance = await _instance_of(async_client, printer.id)
    url = f"{API}/instances/{instance}/valuation"

    empty = await async_client.get(url)
    commissioned = await async_client.post(f"{url}/commission", json={"new_price": 200, "full_life": 100})
    revalued = await async_client.post(f"{url}/revaluations", json={"residual_value": 50, "remaining_life": 40})
    latest = revalued.json()["valuations"][0]
    deleted = await async_client.delete(f"{url}/valuations/{latest['id']}")

    assert empty.status_code == 200 and empty.json()["valuations"] == [] and empty.json()["standing"] is None
    assert commissioned.status_code == 200, commissioned.text
    assert commissioned.json()["basis"] == "prints"
    assert commissioned.json()["standing"]["residual_now"] == 200
    assert revalued.status_code == 200 and latest["kind"] == "revaluation" and latest["deletable"]
    assert deleted.status_code == 200 and [v["kind"] for v in deleted.json()["valuations"]] == ["commission"]


async def test_instance_valuation_takes_the_manage_right(async_client, on, printer_factory):
    printer = await printer_factory()
    filters = await _item(async_client, "Filter", kind="accessory", basis="prints")
    await _receive(async_client, filters["id"], 0)
    await _install(async_client, filters["id"], printer.id)
    instance = await _instance_of(async_client, printer.id)
    operator = await _person(async_client, "olga", groups=["Operators"])

    read = await async_client.get(f"{API}/instances/{instance}/valuation", headers=operator)
    write = await async_client.post(
        f"{API}/instances/{instance}/valuation/commission",
        json={"new_price": 200, "full_life": 100},
        headers=operator,
    )

    assert (read.status_code, write.status_code) == (403, 403)


async def test_the_stock_routes_answer_404_with_the_switch_off(async_client, db_session, printer_factory):
    await _switch(db_session, False)
    printer = await printer_factory()

    instance = await async_client.get(f"{API}/instances/1/valuation")
    preview = await async_client.get(f"{API}/installations/preview?item_id=1&printer_id={printer.id}")
    printer_route = await async_client.get(f"/api/v1/printers/{printer.id}/depreciation")
    marks = await async_client.get(f"/api/v1/printers/{printer.id}/accessory-marks")

    assert instance.status_code == 404 and instance.json()["detail"]["error"] == "extended_maintenance_off"
    assert preview.status_code == 404
    assert printer_route.status_code == 200
    assert marks.status_code == 200 and marks.json() == {"conflicts": [], "unaccounted": []}


async def test_a_refusal_reaches_the_client_in_ukrainian(async_client, on, db_session, printer_factory):
    printer = await printer_factory()
    plate = await _item(async_client, "Plate", basis="prints")
    await _receive(async_client, plate["id"], 12)
    await _install_automatic(db_session, plate["id"], printer.id)  # its price waits on the printer
    instance = await _instance_of(async_client, printer.id)

    refused = await async_client.post(
        f"{API}/instances/{instance}/valuation/commission", json={"new_price": 12, "full_life": 10}, headers=UK
    )

    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["error"] == "price_pending_on_carrier"
    assert "чекає" in detail["message"]
    # Discarding the waiting price in the same request values the part.
    valued = await async_client.post(
        f"{API}/instances/{instance}/valuation/commission",
        json={"new_price": 12, "full_life": 10, "discard_pending": True},
    )
    assert valued.status_code == 200, valued.text


async def test_discarding_a_waiting_price_takes_the_manage_right(async_client, on, db_session, printer_factory):
    printer = await printer_factory()
    plate = await _item(async_client, "Plate", basis="prints")
    await _receive(async_client, plate["id"], 12)
    await _install_automatic(db_session, plate["id"], printer.id)
    pending = await db_session.scalar(select(PendingCarrierPrice.id))
    operator = await _person(async_client, "olga", groups=["Operators"])

    refused = await async_client.post(f"{API}/pending-prices/{pending}/discard", headers=operator)
    discarded = await async_client.post(f"{API}/pending-prices/{pending}/discard")

    assert refused.status_code == 403
    assert discarded.status_code == 200, discarded.text


async def test_the_life_list_names_the_waiting_prices(async_client, on, db_session, printer_factory):
    """A row that needs action names its waiting prices, so a person can let them go from it."""
    printer = await printer_factory()
    plate = await _item(async_client, "Plate", basis="prints")
    await _receive(async_client, plate["id"], 12)
    await _install_automatic(db_session, plate["id"], printer.id)
    pending = await db_session.scalar(select(PendingCarrierPrice.id))

    listed = (await async_client.get(f"{API}/life")).json()
    row = next(row for row in listed["subjects"] if row["subject"] == {"kind": "printer", "id": printer.id})
    assert (row["needs_action"], row["pending_amount"], row["pending_ids"]) == (True, 12.0, [pending])

    await async_client.post(f"{API}/pending-prices/{pending}/discard")
    listed = (await async_client.get(f"{API}/life")).json()
    # A printer with no valuation and nothing waiting on it has no row.
    assert [row for row in listed["subjects"] if row["subject"] == {"kind": "printer", "id": printer.id}] == []


# -- the money preview ----------------------------------------------------------------------


async def _preview(client, item_id: int, printer_id: int) -> dict:
    response = await client.get(f"{API}/installations/preview?item_id={item_id}&printer_id={printer_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _routed(db, act_id: int) -> str | None:
    return await db.scalar(
        select(SparePartActLine.value_state).where(SparePartActLine.act_id == act_id, SparePartActLine.amount < 0)
    )


async def test_the_preview_is_what_the_install_does(async_client, on, db_session, printer_factory):
    commissioned = await printer_factory(name="A")
    await _commission_printer(async_client, commissioned.id)
    bare = await printer_factory(name="B")
    plate = await _item(async_client, "Plate", basis="prints")
    filters = await _item(async_client, "Filter", kind="accessory", basis="prints", life=100, separately=True)
    await _receive(async_client, plate["id"], 12)
    await _receive(async_client, plate["id"], 12)
    await _receive(async_client, filters["id"], 200)

    to_carrier = await _preview(async_client, plate["id"], commissioned.id)
    act = await _install(async_client, plate["id"], commissioned.id)
    assert (to_carrier["route"], to_carrier["carrier"]["kind"], to_carrier["amount"]) == ("carrier", "printer", 12)
    assert await _routed(db_session, act["id"]) == "added"

    lifeless = await _preview(async_client, plate["id"], bare.id)
    act = await _install(async_client, plate["id"], bare.id)
    assert (lifeless["route"], lifeless["carrier"]["id"]) == ("no_life", bare.id)
    assert await _routed(db_session, act["id"]) is None  # a person's install: the price reaches no print

    own = await _preview(async_client, filters["id"], bare.id)
    await _install(async_client, filters["id"], bare.id)
    assert (own["route"], own["carrier"], own["amount"]) == ("own", None, 200)
    instance = await _instance_of(async_client, bare.id, filters["id"])
    valuation = (await async_client.get(f"{API}/instances/{instance}/valuation")).json()
    assert [v["kind"] for v in valuation["valuations"]] == ["commission"]

    nothing = await _preview(async_client, plate["id"], bare.id)  # none left in stock
    assert nothing["route"] == "none"


async def test_a_filter_not_separate_passes_its_price_to_the_printer(async_client, on, db_session, printer_factory):
    printer = await printer_factory()
    await _commission_printer(async_client, printer.id)
    filters = await _item(async_client, "Filter", kind="accessory", basis="prints")
    await _receive(async_client, filters["id"], 200)

    preview = await _preview(async_client, filters["id"], printer.id)
    act = await _install(async_client, filters["id"], printer.id)

    assert (preview["route"], preview["carrier"]["kind"], preview["carrier"]["id"]) == (
        "carrier",
        "printer",
        printer.id,
    )
    assert await _routed(db_session, act["id"]) == "added"


# -- the life list and the marks --------------------------------------------------------------


async def test_the_life_list_carries_every_subject(async_client, on, printer_factory):
    printer = await printer_factory()
    await _commission_printer(async_client, printer.id)
    nozzle = await _item(async_client, "Nozzle", basis="prints", life=50)
    await _receive(async_client, nozzle["id"], 0)
    await _install(async_client, nozzle["id"], printer.id)

    listed = (await async_client.get(f"{API}/life")).json()

    kinds = sorted((row["subject"]["kind"], row["level"]) for row in listed["subjects"])
    assert kinds == [("instance", "ok"), ("printer", "ok")]
    printer_row = next(row for row in listed["subjects"] if row["subject"]["kind"] == "printer")
    assert (printer_row["subject"]["id"], printer_row["basis"], printer_row["life"]) == (printer.id, "hours", 5000)


async def test_the_life_list_keeps_to_the_callers_printers(async_client, on, farm):
    await _commission_printer(async_client, farm["a"].id)
    await _commission_printer(async_client, farm["b"].id)

    listed = (await async_client.get(f"{API}/life", headers=farm["alice"])).json()

    assert [row["subject"]["id"] for row in listed["subjects"]] == [farm["a"].id]


async def test_the_accessory_marks_of_a_printer(async_client, on, printer_factory):
    from backend.app.services.bambu_mqtt import ModuleReport, ReportedModule

    printer = await printer_factory()
    await accessory_reports.on_report(
        printer.id, ModuleReport(modules=(ReportedModule(name="ahb", serial="HUB-1", ams_unit=None),)), 0
    )
    try:
        marks = await async_client.get(f"/api/v1/printers/{printer.id}/accessory-marks")
    finally:
        accessory_reports.forget(printer.id)

    assert marks.status_code == 200
    assert marks.json() == {"conflicts": [], "unaccounted": ["HUB-1"]}


# -- the archive --------------------------------------------------------------------------------


async def test_the_archive_answers_its_wear_rows(async_client, on, db_session, printer_factory, archive_factory):
    from backend.app.models.print_wear_row import PrintWearRow

    printer = await printer_factory()
    archive = await archive_factory(printer.id, wear_cost=3.0, wear_printer_cost=2.0, wear_stamped=True)
    db_session.add(
        PrintWearRow(
            archive_id=archive.id,
            instance_id=None,
            subject_code="SI-0001",
            subject_name="Filter",
            subject_serial=None,
            basis="prints",
            units=1.0,
            amount=1.0,
            rate=1.0,
            restored=False,
        )
    )
    await db_session.commit()

    answered = (await async_client.get(f"/api/v1/archives/{archive.id}")).json()

    assert (answered["wear_cost"], answered["wear_printer_cost"]) == (3.0, 2.0)
    assert [(row["subject_code"], row["amount"]) for row in answered["wear_rows"]] == [("SI-0001", 1.0)]


async def test_the_parts_in_an_accessory_are_listed_by_their_carrier(async_client, on, printer_factory, farm):
    filters = await _item(async_client, "Filter", kind="accessory", basis="prints")
    cassette = await _item(async_client, "Cassette", basis="prints")
    await _receive(async_client, filters["id"], 0)
    await _receive(async_client, cassette["id"], 0)
    await _install(async_client, filters["id"], farm["b"].id)
    carrier = await _instance_of(async_client, farm["b"].id, filters["id"])
    put = await async_client.post(
        f"{API}/installations", json={"printer_id": None, "carrier_instance_id": carrier, "item_id": cassette["id"]}
    )
    assert put.status_code == 200, put.text

    listed = await async_client.get(f"{API}/installations?carrier_instance_id={carrier}")
    foreign = await async_client.get(f"{API}/installations?carrier_instance_id={carrier}", headers=farm["alice"])

    assert [(row["item"]["id"], row["carrier_instance_id"]) for row in listed.json()] == [(cassette["id"], carrier)]
    assert foreign.status_code == 404  # the accessory stands on a printer outside her scope


async def test_a_part_in_an_accessory_is_shown_where_its_accessory_stands(async_client, on, printer_factory, farm):
    """The item page names the accessory a part is in and the printer it stands on — inside the
    scope; outside it, neither (a part bound to no printer is not everyone's to place)."""
    filters = await _item(async_client, "Filter", kind="accessory", basis="prints")
    cassette = await _item(async_client, "Cassette", basis="prints")
    await _receive(async_client, filters["id"], 0)
    await _receive(async_client, cassette["id"], 0)
    await _install(async_client, filters["id"], farm["b"].id)
    carrier = await _instance_of(async_client, farm["b"].id, filters["id"])
    put = await async_client.post(
        f"{API}/installations", json={"printer_id": None, "carrier_instance_id": carrier, "item_id": cassette["id"]}
    )
    assert put.status_code == 200, put.text

    mine = (await async_client.get(f"{API}/items/{cassette['id']}/stock")).json()["instances"]
    hers = (await async_client.get(f"{API}/items/{cassette['id']}/stock", headers=farm["alice"])).json()["instances"]

    assert [(row["carrier_code"], row["printer_id"], row["printer_name"]) for row in mine] == [
        (f"SI-{carrier:04d}", farm["b"].id, farm["b"].name)
    ]
    assert [(row["carrier_code"], row["printer_id"], row["installation_id"]) for row in hers] == [(None, None, None)]


# -- a unit's serial (spec equipment-wear §2) ---------------------------------------------------


async def test_a_units_serial_can_be_set_and_corrected(async_client, on, db_session):
    """A unit received without a serial (or with a typo) gets one later: normalised, unique among
    live units, only on an accessory; a changed serial is no longer one a report named."""
    from backend.app.models.spare_parts_stock import SparePartInstance

    ams = await _item(async_client, "AMS", kind="ams", basis="grams")
    part = await _item(async_client, "Nozzle", basis="hours")
    await _receive(async_client, ams["id"], 300, serials=("AMS-1",))
    await _receive(async_client, ams["id"], 300)
    await _receive(async_client, part["id"], 30)
    units = list((await db_session.execute(select(SparePartInstance).order_by(SparePartInstance.id))).scalars())
    first, second, nozzle = units[0].id, units[1].id, units[2].id
    await db_session.execute(
        update(SparePartInstance).where(SparePartInstance.id == first).values(serial_reported=True)
    )
    await db_session.commit()

    set_ = await async_client.patch(f"{API}/instances/{second}", json={"serial": "  ams-2 "})
    assert set_.status_code == 200, set_.text
    assert set_.json()["serial"] == "AMS-2"

    taken = await async_client.patch(f"{API}/instances/{second}", json={"serial": "ams-1"}, headers=UK)
    assert taken.status_code == 409
    assert taken.json()["detail"]["error"] == "serial_taken"

    corrected = await async_client.patch(f"{API}/instances/{first}", json={"serial": "AMS-10"})
    assert corrected.status_code == 200, corrected.text
    stored = await db_session.get(SparePartInstance, first, populate_existing=True)
    assert (stored.serial, stored.serial_reported) == ("AMS-10", False)

    cleared = await async_client.patch(f"{API}/instances/{second}", json={"serial": None})
    assert cleared.status_code == 200 and cleared.json()["serial"] is None

    refused = await async_client.patch(f"{API}/instances/{nozzle}", json={"serial": "N-1"})
    assert refused.status_code == 422
    assert refused.json()["detail"]["error"] == "serial_not_accessory"


# -- the archive list's wear ---------------------------------------------------------------------


async def test_the_archive_list_counts_a_prints_wear_rows(
    async_client, on, db_session, printer_factory, archive_factory
):
    """A print with accessory rows and no money anywhere still opens what it wore: the list says
    how many rows it has, the rows themselves stay on the detail view."""
    from backend.app.models.print_wear_row import PrintWearRow

    printer = await printer_factory()
    worn = await archive_factory(printer.id, wear_stamped=True, wear_rows_done=True)
    bare = await archive_factory(printer.id)
    db_session.add(
        PrintWearRow(
            archive_id=worn.id,
            instance_id=None,
            subject_code="SI-0001",
            subject_name="AMS Bambu",
            subject_serial=None,
            basis="grams",
            units=40.0,
            amount=None,
            rate=None,
        )
    )
    await db_session.commit()

    listed = (await async_client.get("/api/v1/archives/")).json()["data"]

    counts = {entry["id"]: entry["wear_rows_count"] for entry in listed}
    assert counts == {worn.id: 1, bare.id: 0}
    assert all(entry["wear_rows"] == [] for entry in listed)
