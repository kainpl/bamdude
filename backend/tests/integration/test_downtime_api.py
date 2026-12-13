"""The downtime API (``/api/v1/downtime``, «Extended maintenance»).

Switched off, every route answers 404 ``extended_maintenance_off`` and the rows stay. On: the
journal lists records newest first under the caller's printer scope (a record of a deleted
printer only without a scope), a person opens one by hand (409 beside an open one), edits,
closes, dismisses it (optionally putting its HMS code on the farm's list), gives a cause to
several at once — all or nothing, inside the scope — ticks the tasks done in it and deletes it.
Causes are localised by their code; HMS exclusions are listed, added and removed.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import func, select

from backend.app.models.downtime import DowntimeCause, DowntimeHmsExclusion, DowntimeRecord
from backend.app.models.maintenance import MaintenanceHistory, MaintenanceType, PrinterMaintenance
from backend.app.models.settings import Settings
from backend.app.services import downtime_records
from backend.app.services.downtime_records import Trigger
from backend.app.services.maintenance_reset import NOBODY
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/downtime"
T0 = datetime(2026, 12, 1, 8, 0)
T1 = datetime(2026, 12, 1, 9, 0)
T2 = datetime(2026, 12, 1, 10, 0)
T3 = datetime(2026, 12, 1, 11, 0)
T4 = datetime(2026, 12, 1, 12, 0)


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value="true" if on else "false"))
    else:
        row.value = "true" if on else "false"
    await db.commit()


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


async def _closed(db, printer_id: int, start: datetime, end: datetime, **kw) -> int:
    record = await downtime_records.open_manual(
        db,
        printer_id,
        started_at=start,
        ended_at=end,
        cause_id=kw.get("cause_id"),
        description=kw.get("description"),
        performer=NOBODY,
    )
    if kw.get("dismissed"):
        await downtime_records.mark_not_downtime(db, record, value=True, exclude_hms=False)
    await db.commit()
    return record.id


async def _open(db, printer_id: int, start: datetime = T4, **trigger) -> int:
    found = await downtime_records.open_or_attach(
        db, printer_id, Trigger(kind=trigger.pop("kind", "offline"), at=start, **trigger)
    )
    await db.commit()
    return found[0].id


async def _cause(db, code: str | None = "nozzle_clog", name: str = "Nozzle clog", archived: bool = False) -> int:
    cause = DowntimeCause(cause_code=code, name=name, category="hotend", is_archived=archived)
    db.add(cause)
    await db.commit()
    return cause.id


async def _record(db, record_id: int) -> DowntimeRecord | None:
    return await db.scalar(
        select(DowntimeRecord).where(DowntimeRecord.id == record_id).execution_options(populate_existing=True)
    )


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=None)


class TestTheSwitch:
    async def test_switched_off_every_route_answers_404(self, async_client, db_session):
        from backend.app.main import app

        routes = [
            (m, r.path) for r in app.routes if isinstance(r, APIRoute) and r.path.startswith(API) for m in r.methods
        ]
        assert len(routes) >= 15
        for method, path in routes:
            url = path
            for name in ("record_id", "cause_id", "exclusion_id", "part_id", "wait_id"):
                url = url.replace("{" + name + "}", "1")
            response = await async_client.request(method, url, json={})
            assert response.status_code == 404, (method, path, response.text)
            assert response.json()["detail"]["error"] == "extended_maintenance_off", (method, path)

    async def test_switched_on_again_the_rows_show_as_they_were(self, async_client, db_session, printer_factory):
        printer = await printer_factory(name="A")
        await _switch(db_session, True)
        record_id = await _closed(db_session, printer.id, T0, T1)
        await _switch(db_session, False)
        assert (await async_client.get(f"{API}/records")).status_code == 404
        await _switch(db_session, True)

        listed = await async_client.get(f"{API}/records")

        assert [item["id"] for item in listed.json()["items"]] == [record_id]


class TestTheJournal:
    async def test_the_filters(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        cause_id = await _cause(on)
        bare = await _closed(on, a.id, T0, T1)
        caused = await _closed(on, a.id, T1, T2, cause_id=cause_id)
        dismissed = await _closed(on, a.id, T2, T3, dismissed=True)
        current = await _open(on, a.id, T4)

        async def ids(query: str = "") -> tuple[list[int], int]:
            response = await async_client.get(f"{API}/records{query}")
            assert response.status_code == 200, response.text
            return [item["id"] for item in response.json()["items"]], response.json()["total"]

        assert await ids() == ([current, caused, bare], 3)  # newest first, no dismissed
        assert await ids("?include_dismissed=true") == ([current, dismissed, caused, bare], 4)
        assert await ids("?state=open") == ([current], 1)
        assert await ids("?state=closed") == ([caused, bare], 2)
        assert await ids("?state=closed&without_cause=true") == ([bare], 1)
        assert await ids("?limit=1&offset=1") == ([caused], 3)
        # A period takes what overlaps it.
        assert await ids(f"?since={T1.isoformat()}&until={T2.isoformat()}") == ([caused, bare], 2)

    async def test_an_item_carries_its_cause_and_what_triggered_it(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        cause_id = await _cause(on)
        await _closed(on, a.id, T0, T1, cause_id=cause_id)
        await _open(on, a.id, T4, kind="hms", hms_code="0300120000010001", hms_text="Nozzle clog")

        items = (await async_client.get(f"{API}/records")).json()["items"]

        assert items[0]["state"] == "open" and items[0]["event_kinds"] == ["hms"]
        assert items[0]["duration_seconds"] is None and items[0]["printer_name"] == "A"
        assert items[1]["cause_name"] == "Nozzle clog" and items[1]["duration_seconds"] == 3600

    async def test_the_summary_counts_open_and_without_cause(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        await _closed(on, a.id, T0, T1)
        await _closed(on, a.id, T1, T2, dismissed=True)
        await _open(on, a.id, T4)

        assert (await async_client.get(f"{API}/summary")).json() == {"open": 1, "without_cause": 1}

    async def test_a_record_shows_its_events_tasks_parts_and_photos(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _open(on, a.id, T4, kind="hms", hms_code="0300120000010001", hms_text="Nozzle clog")

        response = await async_client.get(f"{API}/records/{record_id}")

        assert response.status_code == 200, response.text
        body = response.json()
        assert [event["hms_code"] for event in body["events"]] == ["0300120000010001"]
        assert body["tasks"] == [] and body["parts"] == [] and body["photos"] == []
        assert body["printer_model"] == a.model

    async def test_an_unknown_record_is_404(self, async_client, on):
        response = await async_client.get(f"{API}/records/999")

        assert response.status_code == 404
        assert response.json()["detail"] == "Downtime record not found"


class TestThePrinterScope:
    async def test_a_person_sees_only_their_printers_records(self, async_client, on, farm):  # noqa: F811
        own = await _closed(on, farm["a"].id, T0, T1)
        other = await _closed(on, farm["b"].id, T1, T2)
        gone = await _closed(on, farm["c"].id, T2, T3)
        await downtime_records.forget_printer(on, farm["c"].id, at=T3)
        await on.commit()
        alice = farm["alice"]

        listed = await async_client.get(f"{API}/records", headers=alice)
        foreign = await async_client.get(f"{API}/records/{other}", headers=alice)
        detached = await async_client.get(f"{API}/records/{gone}", headers=alice)
        summary = await async_client.get(f"{API}/summary", headers=alice)
        everyone = await async_client.get(f"{API}/records")

        assert [item["id"] for item in listed.json()["items"]] == [own]
        assert foreign.status_code == 404 and foreign.json()["detail"] == "Downtime record not found"
        assert detached.status_code == 404
        assert summary.json() == {"open": 0, "without_cause": 1}
        assert sorted(item["id"] for item in everyone.json()["items"]) == sorted([own, other, gone])

    async def test_a_person_cannot_list_another_printers_records(self, async_client, on, farm):  # noqa: F811
        response = await async_client.get(f"{API}/records?printer_id={farm['b'].id}", headers=farm["alice"])

        assert response.status_code == 404


class TestBulkCause:
    async def test_one_cause_for_the_selected_records_only(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        cause_id = await _cause(on)
        picked = [await _closed(on, a.id, T0, T1), await _closed(on, a.id, T1, T2)]
        left = await _closed(on, a.id, T2, T3)

        response = await async_client.post(
            f"{API}/records/bulk-cause", json={"record_ids": picked, "cause_id": cause_id, "description": "Clog"}
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"updated": 2}
        assert [(await _record(on, rid)).cause_id for rid in picked] == [cause_id, cause_id]
        assert (await _record(on, picked[0])).description == "Clog"
        assert (await _record(on, left)).cause_id is None

    async def test_one_foreign_id_writes_nothing_for_a_person(self, async_client, on, farm):  # noqa: F811
        cause_id = await _cause(on)
        own = await _closed(on, farm["a"].id, T0, T1)
        other = await _closed(on, farm["b"].id, T1, T2)
        gone = await _closed(on, farm["c"].id, T2, T3)
        await downtime_records.forget_printer(on, farm["c"].id, at=T3)
        await on.commit()

        foreign = await async_client.post(
            f"{API}/records/bulk-cause", json={"record_ids": [own, other], "cause_id": cause_id}, headers=farm["alice"]
        )
        detached = await async_client.post(
            f"{API}/records/bulk-cause", json={"record_ids": [own, gone], "cause_id": cause_id}, headers=farm["alice"]
        )

        assert foreign.status_code == 404 and foreign.json()["detail"] == "Downtime record not found"
        assert detached.status_code == 404
        assert [(await _record(on, rid)).cause_id for rid in (own, other, gone)] == [None, None, None]

    async def test_one_foreign_id_is_403_for_a_scoped_key(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        b = await printer_factory(name="B")
        cause_id = await _cause(on)
        own = await _closed(on, a.id, T0, T1)
        other = await _closed(on, b.id, T1, T2)
        created = await async_client.post(
            "/api/v1/api-keys/",
            json={"name": "only-a", "can_manage_maintenance": True, "can_read_status": True, "printer_ids": [a.id]},
        )
        headers = {"X-API-Key": created.json()["key"]}

        response = await async_client.post(
            f"{API}/records/bulk-cause", json={"record_ids": [own, other], "cause_id": cause_id}, headers=headers
        )

        assert response.status_code == 403
        assert [(await _record(on, rid)).cause_id for rid in (own, other)] == [None, None]

    async def test_an_unknown_id_writes_nothing(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        cause_id = await _cause(on)
        own = await _closed(on, a.id, T0, T1)

        response = await async_client.post(
            f"{API}/records/bulk-cause", json={"record_ids": [own, 999], "cause_id": cause_id}
        )

        assert response.status_code == 404
        assert (await _record(on, own)).cause_id is None

    async def test_an_archived_cause_is_refused(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        cause_id = await _cause(on, archived=True)
        own = await _closed(on, a.id, T0, T1)

        response = await async_client.post(
            f"{API}/records/bulk-cause", json={"record_ids": [own], "cause_id": cause_id}
        )

        assert response.status_code == 422
        assert (await _record(on, own)).cause_id is None


class TestAPersonsRecord:
    async def test_a_manual_open_beside_an_open_one_is_409_with_its_id(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        current = await _open(on, a.id, T4)

        response = await async_client.post(f"{API}/records", json={"printer_id": a.id, "started_at": T3.isoformat()})

        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "record_already_open"
        assert response.json()["detail"]["record_id"] == current

    async def test_a_backdated_record_beside_an_open_one_is_written(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        await _open(on, a.id, T4)

        response = await async_client.post(
            f"{API}/records",
            json={"printer_id": a.id, "started_at": T0.isoformat(), "ended_at": T1.isoformat(), "description": "Belt"},
        )

        assert response.status_code == 201, response.text
        assert response.json()["state"] == "closed" and response.json()["opened_by"] == "person"

    async def test_an_end_before_the_start_is_422(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _closed(on, a.id, T1, T2)

        created = await async_client.post(
            f"{API}/records", json={"printer_id": a.id, "started_at": T2.isoformat(), "ended_at": T1.isoformat()}
        )
        patched = await async_client.patch(f"{API}/records/{record_id}", json={"ended_at": T0.isoformat()})

        assert created.status_code == 422 and patched.status_code == 422
        assert _when((await async_client.get(f"{API}/records/{record_id}")).json()["ended_at"]) == T2

    async def test_a_null_start_leaves_it_unchanged(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _closed(on, a.id, T1, T2)

        response = await async_client.patch(
            f"{API}/records/{record_id}", json={"started_at": None, "description": "Hm"}
        )

        assert response.status_code == 200, response.text
        assert _when(response.json()["started_at"]) == T1 and response.json()["description"] == "Hm"

    async def test_close_ends_an_open_record(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _open(on, a.id, T0)

        closed = await async_client.post(f"{API}/records/{record_id}/close", json={"ended_at": T1.isoformat()})
        again = await async_client.post(f"{API}/records/{record_id}/close", json={})

        assert closed.status_code == 200, closed.text
        assert _when(closed.json()["ended_at"]) == T1 and closed.json()["auto_ended_at"] is None
        assert again.status_code == 422

    async def test_not_downtime_with_exclude_hms_adds_the_code_once(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _open(on, a.id, T0, kind="hms", hms_code="0300_1200_0001_0001", hms_text="X")

        first = await async_client.post(
            f"{API}/records/{record_id}/not-downtime", json={"value": True, "exclude_hms": True}
        )
        second = await async_client.post(
            f"{API}/records/{record_id}/not-downtime", json={"value": True, "exclude_hms": True}
        )

        assert first.status_code == 200, first.text
        assert first.json()["excluded_pattern"] == "0300120000010001"
        assert second.json()["excluded_pattern"] is None
        count = await on.scalar(
            select(func.count())
            .select_from(DowntimeHmsExclusion)
            .where(DowntimeHmsExclusion.pattern == "0300120000010001")
        )
        assert count == 1
        assert (await _record(on, record_id)).not_downtime is True

    async def test_tasks_done_in_a_record_are_reset_and_listed(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        kind = MaintenanceType(name="Clean nozzle", default_interval_hours=100, is_system=False)
        on.add(kind)
        await on.flush()
        item = PrinterMaintenance(printer_id=a.id, maintenance_type_id=kind.id, enabled=True)
        on.add(item)
        await on.commit()
        record_id = await _closed(on, a.id, T0, T1)

        done = await async_client.post(f"{API}/records/{record_id}/tasks", json={"item_ids": [item.id]})
        detail = await async_client.get(f"{API}/records/{record_id}")

        assert done.status_code == 200, done.text
        assert [task["maintenance_type_name"] for task in detail.json()["tasks"]] == ["Clean nozzle"]
        history = await on.scalar(select(MaintenanceHistory).where(MaintenanceHistory.downtime_record_id == record_id))
        assert history is not None
        # The History tab names the record the reset was done in.
        listed = await async_client.get("/api/v1/maintenance/history", params={"printer_id": a.id})
        assert [entry["downtime_record_id"] for entry in listed.json()["items"]] == [record_id]

    async def test_another_printers_task_is_refused(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        b = await printer_factory(name="B")
        kind = MaintenanceType(name="Clean nozzle", default_interval_hours=100, is_system=False)
        on.add(kind)
        await on.flush()
        item = PrinterMaintenance(printer_id=b.id, maintenance_type_id=kind.id, enabled=True)
        on.add(item)
        await on.commit()
        record_id = await _closed(on, a.id, T0, T1)

        response = await async_client.post(f"{API}/records/{record_id}/tasks", json={"item_ids": [item.id]})

        assert response.status_code == 422

    async def test_delete_a_record(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _closed(on, a.id, T0, T1)

        response = await async_client.delete(f"{API}/records/{record_id}")

        assert response.status_code == 200, response.text
        assert await _record(on, record_id) is None


class TestCauses:
    async def test_the_list_is_localised_and_hides_the_archived(self, async_client, on):
        from backend.app import i18n

        seeded = await _cause(on, "nozzle_clog", "Nozzle clog")
        own = await _cause(on, None, "Cat on the printer")
        archived = await _cause(on, None, "Old cause", archived=True)
        before = i18n._current_language
        i18n.set_language_cache("uk")
        try:
            offered = await async_client.get(f"{API}/causes")
            everything = await async_client.get(f"{API}/causes?include_archived=true")
        finally:
            i18n._current_language = before

        names = {cause["id"]: cause["name"] for cause in offered.json()}
        assert names == {seeded: "Засмічене сопло", own: "Cat on the printer"}
        assert archived in {cause["id"] for cause in everything.json()}

    async def test_a_renamed_seeded_cause_keeps_the_farms_name(self, async_client, on):
        from backend.app import i18n

        seeded = await _cause(on, "nozzle_clog", "Nozzle clog")
        renamed = await async_client.patch(f"{API}/causes/{seeded}", json={"name": "Clogged 0.2 nozzle"})
        before = i18n._current_language
        i18n.set_language_cache("uk")
        try:
            offered = await async_client.get(f"{API}/causes")
        finally:
            i18n._current_language = before

        assert renamed.status_code == 200, renamed.text
        assert [cause["name"] for cause in offered.json()] == ["Clogged 0.2 nozzle"]

    async def test_create_and_archive_a_cause(self, async_client, on):
        created = await async_client.post(f"{API}/causes", json={"name": "Power cut", "category": "electrics"})
        cause_id = created.json()["id"]
        archived = await async_client.patch(f"{API}/causes/{cause_id}", json={"is_archived": True})
        bad = await async_client.post(f"{API}/causes", json={"name": "X", "category": "weather"})

        assert created.status_code == 201, created.text
        assert archived.json()["is_archived"] is True
        assert bad.status_code == 422


async def _scoped(db, name: str, *, models: str = '["*"]', swap: bool = False) -> int:
    cause = DowntimeCause(name=name, category="bed", printer_models=models, swap_mode_only=swap)
    db.add(cause)
    await db.commit()
    return cause.id


class TestCauseScope:
    """A cause names the printers it is offered for — models and Swap Mode (``services.downtime_causes``);
    the list offers only those, and a person's write is refused a cause the printer is not offered,
    unless the record has it already."""

    async def test_a_printer_is_offered_what_fits_it(self, async_client, on, printer_factory):
        swapper = await printer_factory(name="S", model="P1S", swap_mode_enabled=True)
        plain = await printer_factory(name="P", model="X1C")
        everywhere = await _scoped(on, "Clog")
        swap = await _scoped(on, "Swapper jammed", swap=True)
        p1s = await _scoped(on, "P1S lid", models='["P1S"]')

        def ids(response):
            assert response.status_code == 200, response.text
            return {cause["id"] for cause in response.json()}

        assert ids(await async_client.get(f"{API}/causes?printer_id={swapper.id}")) == {everywhere, swap, p1s}
        assert ids(await async_client.get(f"{API}/causes?printer_id={plain.id}")) == {everywhere}
        listed = {cause["id"]: cause for cause in (await async_client.get(f"{API}/causes")).json()}
        assert set(listed) == {everywhere, swap, p1s}
        assert (listed[swap]["printer_models"], listed[swap]["swap_mode_only"]) == (["*"], True)
        assert (listed[p1s]["printer_models"], listed[p1s]["swap_mode_only"]) == (["P1S"], False)

    async def test_the_records_list_keeps_the_cause_a_record_has(self, async_client, on, printer_factory):
        plain = await printer_factory(name="P", model="X1C")
        swap = await _scoped(on, "Swapper jammed", swap=True)
        given = await _closed(on, plain.id, T0, T1, cause_id=swap)  # the printer's Swap Mode went off since
        bare = await _closed(on, plain.id, T1, T2)

        def ids(response):
            assert response.status_code == 200, response.text
            return {cause["id"] for cause in response.json()}

        assert swap in ids(await async_client.get(f"{API}/causes?record_id={given}"))
        assert swap not in ids(await async_client.get(f"{API}/causes?record_id={given}&record_id={bare}"))
        assert (await async_client.get(f"{API}/causes?record_id={given}&record_id=999")).status_code == 404

    async def test_a_cause_the_printer_is_not_offered_is_refused(self, async_client, on, printer_factory):
        plain = await printer_factory(name="P", model="X1C")
        swap = await _scoped(on, "Swapper jammed", swap=True)
        record_id = await _closed(on, plain.id, T0, T1)
        given = await _closed(on, plain.id, T1, T2, cause_id=swap)

        created = await async_client.post(
            f"{API}/records",
            json={"printer_id": plain.id, "started_at": T2.isoformat(), "ended_at": T3.isoformat(), "cause_id": swap},
        )
        patched = await async_client.patch(f"{API}/records/{record_id}", json={"cause_id": swap})
        bulk = await async_client.post(f"{API}/records/bulk-cause", json={"record_ids": [record_id], "cause_id": swap})
        kept = await async_client.patch(f"{API}/records/{given}", json={"cause_id": swap, "description": "Swapper"})
        both = await async_client.post(f"{API}/records/bulk-cause", json={"record_ids": [given], "cause_id": swap})

        assert created.status_code == 422 and patched.status_code == 422 and bulk.status_code == 422
        assert patched.json()["detail"] == "This downtime cause is not offered for this printer"
        assert (await _record(on, record_id)).cause_id is None
        assert kept.status_code == 200, kept.text
        assert both.status_code == 200, both.text

    async def test_a_record_of_a_deleted_printer_takes_any_cause(self, async_client, on, printer_factory):
        plain = await printer_factory(name="P", model="X1C")
        swap = await _scoped(on, "Swapper jammed", swap=True)
        record_id = await _closed(on, plain.id, T0, T1)
        record = await _record(on, record_id)
        record.printer_id = None
        await on.commit()

        patched = await async_client.patch(f"{API}/records/{record_id}", json={"cause_id": swap})

        assert patched.status_code == 200, patched.text

    async def test_another_printers_causes_are_not_told(self, async_client, on, farm):  # noqa: F811
        # A printer outside the person's reach cannot be probed through what fits it: the gate
        # refuses the printer before the cause list or the cause check reads it.
        swap = await _scoped(on, "Swapper jammed", swap=True)

        listed = await async_client.get(f"{API}/causes?printer_id={farm['b'].id}", headers=farm["alice"])
        own = await async_client.get(f"{API}/causes?printer_id={farm['a'].id}", headers=farm["alice"])
        opened = await async_client.post(
            f"{API}/records",
            json={"printer_id": farm["b"].id, "started_at": T0.isoformat(), "cause_id": swap},
            headers=farm["alice"],
        )

        assert listed.status_code == 404, listed.text
        assert own.status_code == 200, own.text
        assert opened.status_code == 404, opened.text

    async def test_the_editor_scopes_a_cause(self, async_client, on):
        created = await async_client.post(
            f"{API}/causes",
            json={"name": "Lid", "category": "other", "printer_models": ["P1S", "X1C"], "swap_mode_only": True},
        )
        everywhere = await async_client.post(
            f"{API}/causes", json={"name": "Any", "category": "other", "printer_models": ["P1S", "*"]}
        )
        cause_id = created.json()["id"]
        moved = await async_client.patch(f"{API}/causes/{cause_id}", json={"printer_models": ["H2D"]})
        unchanged = await async_client.patch(f"{API}/causes/{cause_id}", json={"printer_models": None})
        unknown = await async_client.post(
            f"{API}/causes", json={"name": "Z", "category": "other", "printer_models": ["Z9"]}
        )
        empty = await async_client.patch(f"{API}/causes/{cause_id}", json={"printer_models": []})

        assert created.status_code == 201, created.text
        assert (created.json()["printer_models"], created.json()["swap_mode_only"]) == (["P1S", "X1C"], True)
        assert everywhere.json()["printer_models"] == ["*"]
        assert moved.json()["printer_models"] == ["H2D"]
        assert unchanged.json()["printer_models"] == ["H2D"]
        assert unknown.status_code == 422 and empty.status_code == 422


class TestHmsExclusions:
    async def test_a_code_without_a_note_reads_the_catalogue_text(self, async_client, on):
        """A built-in code has no note: the list shows what the HMS catalogue says the codes it matches are."""
        on.add(DowntimeHmsExclusion(pattern="12??2?0000020001", seeded=True))
        on.add(DowntimeHmsExclusion(pattern="0300120000010099", note="Ours", seeded=False))
        await on.commit()

        rows = {row["pattern"]: row for row in (await async_client.get(f"{API}/hms-exclusions")).json()}

        assert "AMS lite" in (rows["12??2?0000020001"]["description"] or "")
        assert "run out" in rows["12??2?0000020001"]["description"]
        assert rows["0300120000010099"]["note"] == "Ours"

    async def test_add_list_and_remove(self, async_client, on):
        added = await async_client.post(
            f"{API}/hms-exclusions", json={"pattern": "0700_2?00_0002_0001", "note": "Runout"}
        )
        twice = await async_client.post(f"{API}/hms-exclusions", json={"pattern": "07002?0000020001"})
        bad = await async_client.post(f"{API}/hms-exclusions", json={"pattern": "XYZ"})
        listed = await async_client.get(f"{API}/hms-exclusions")
        removed = await async_client.delete(f"{API}/hms-exclusions/{added.json()['id']}")

        assert added.status_code == 201, added.text
        assert added.json()["pattern"] == "07002?0000020001"
        assert twice.status_code == 409 and twice.json()["detail"]["error"] == "pattern_exists"
        assert bad.status_code == 422
        assert "07002?0000020001" in {row["pattern"] for row in listed.json()}
        assert removed.status_code == 200
        assert (
            await on.scalar(select(DowntimeHmsExclusion).where(DowntimeHmsExclusion.pattern == "07002?0000020001"))
            is None
        )
