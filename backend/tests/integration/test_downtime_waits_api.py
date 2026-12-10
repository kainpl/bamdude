"""The downtime waits API (``/api/v1/downtime/waits``, spec downtime-waits §6).

Switched off, it answers 404 ``extended_maintenance_off``. On: the waits are listed newest first
under the caller's printer scope (a wait of a deleted printer only without a scope), filtered by
printer, reason and period; a wait marked «not counted» is shown only when asked for. A person
with the update right marks a wait «not counted» and writes its note.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from backend.app.models.downtime import DowntimeWait
from backend.app.models.settings import Settings
from backend.app.services import downtime_waits
from backend.tests.integration.test_printer_scope_n62 import (
    PASSWORD,
    _group_id,
    _login,
    farm,  # noqa: F401 -- N62's person fixture
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/downtime/waits"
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


async def _wait(
    db, printer_id: int, start: datetime, end: datetime | None, *, reason="filament_runout", not_counted=False
) -> int:
    wait = await downtime_waits.open_wait(db, printer_id, reason=reason, at=start)
    assert wait is not None
    if end is not None:
        await downtime_waits.close_open(db, printer_id, at=end)
    if not_counted:
        await downtime_waits.edit(db, wait, not_counted=True)
    await db.commit()
    return wait.id


async def _row(db, wait_id: int) -> DowntimeWait | None:
    return await db.scalar(
        select(DowntimeWait).where(DowntimeWait.id == wait_id).execution_options(populate_existing=True)
    )


async def _ids(client, query: str = "", headers=None) -> tuple[list[int], int]:
    response = await client.get(f"{API}{query}", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    return [item["id"] for item in body["items"]], body["total"]


async def test_the_list_pages_newest_first_and_counts(async_client, on, printer_factory):
    a = await printer_factory(name="A")
    first = await _wait(on, a.id, T0, T1)
    second = await _wait(on, a.id, T1, T2, reason="door_open")
    third = await _wait(on, a.id, T2, T3)

    assert await _ids(async_client, "?limit=2") == ([third, second], 3)
    assert await _ids(async_client, "?limit=2&offset=2") == ([first], 3)

    item = (await async_client.get(API)).json()["items"][0]
    assert item == {
        "id": third,
        "printer_id": a.id,
        "printer_name": "A",
        "reason": "filament_runout",
        "hms_code": None,
        "hms_text": None,
        "started_at": T2.isoformat(),
        "ended_at": T3.isoformat(),
        "duration_seconds": 3600,
        "start_approximate": False,
        "end_approximate": False,
        "not_counted": False,
        "note": None,
        "archive_id": None,
        "print_name": None,
    }


async def test_the_list_filters_printer_reason_period_and_not_counted(async_client, on, printer_factory):
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    early = await _wait(on, a.id, T0, T1)
    door = await _wait(on, a.id, T2, T3, reason="door_open")
    on_b = await _wait(on, b.id, T1, T2)
    hidden = await _wait(on, b.id, T3, T4, reason="person_pause", not_counted=True)

    assert await _ids(async_client) == ([door, on_b, early], 3)
    assert await _ids(async_client, "?include_not_counted=true") == ([hidden, door, on_b, early], 4)
    assert await _ids(async_client, f"?printer_id={a.id}") == ([door, early], 2)
    assert await _ids(async_client, "?reason=door_open") == ([door], 1)
    # A period takes the waits that overlap it.
    assert await _ids(async_client, f"?since={T1.isoformat()}&until={T2.isoformat()}") == ([on_b, early], 2)
    assert (await async_client.get(f"{API}?reason=coffee")).status_code == 422


async def test_an_open_wait_has_no_duration(async_client, on, printer_factory):
    a = await printer_factory(name="A")
    await _wait(on, a.id, T0, None)

    [item] = (await async_client.get(API)).json()["items"]

    assert item["ended_at"] is None and item["duration_seconds"] is None


async def test_a_scoped_person_sees_only_their_printers(async_client, on, farm):  # noqa: F811
    own = await _wait(on, farm["a"].id, T0, T1)
    other = await _wait(on, farm["b"].id, T1, T2)
    gone = await _wait(on, farm["c"].id, T2, T3)
    await downtime_waits.forget_printer(on, farm["c"].id, at=T3)
    await on.commit()

    assert await _ids(async_client, headers=farm["alice"]) == ([own], 1)
    foreign = await async_client.get(f"{API}?printer_id={farm['b'].id}", headers=farm["alice"])
    assert foreign.status_code == 404
    assert await _ids(async_client) == ([gone, other, own], 3)


async def test_a_key_naming_a_printer_outside_its_list_is_refused(async_client, on, printer_factory):
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    own = await _wait(on, a.id, T0, T1)
    await _wait(on, b.id, T1, T2)
    created = await async_client.post(
        "/api/v1/api-keys/",
        json={"name": "only-a", "can_manage_maintenance": True, "can_read_status": True, "printer_ids": [a.id]},
    )
    headers = {"X-API-Key": created.json()["key"]}

    refused = await async_client.get(f"{API}?printer_id={b.id}", headers=headers)

    assert refused.status_code == 403
    assert await _ids(async_client, headers=headers) == ([own], 1)


async def test_a_key_patching_a_wait_of_another_printer_is_refused_403(async_client, on, printer_factory):
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    await _wait(on, a.id, T0, T1)
    foreign = await _wait(on, b.id, T1, T2)
    created = await async_client.post(
        "/api/v1/api-keys/",
        json={"name": "only-a", "can_manage_maintenance": True, "can_read_status": True, "printer_ids": [a.id]},
    )
    headers = {"X-API-Key": created.json()["key"]}

    refused = await async_client.patch(f"{API}/{foreign}", json={"note": "y"}, headers=headers)

    assert refused.status_code == 403
    assert (await _row(on, foreign)).note is None


async def test_patch_marks_not_counted_and_writes_a_note(async_client, on, farm):  # noqa: F811
    wait_id = await _wait(on, farm["a"].id, T0, T1)
    other = await _wait(on, farm["b"].id, T1, T2)

    marked = await async_client.patch(f"{API}/{wait_id}", json={"not_counted": True})
    assert marked.status_code == 200, marked.text
    assert marked.json()["not_counted"] is True

    kept = await async_client.patch(f"{API}/{wait_id}", json={"not_counted": None, "note": "x"})
    assert kept.status_code == 200, kept.text
    assert (kept.json()["not_counted"], kept.json()["note"]) == (True, "x")
    row = await _row(on, wait_id)
    assert (row.not_counted, row.note) == (True, "x")

    cleared = await async_client.patch(f"{API}/{wait_id}", json={"note": ""})
    assert cleared.json()["note"] is None

    viewers = await _group_id(async_client, "Viewers")
    viewer = await async_client.post(
        "/api/v1/users/", json={"username": "victor", "password": PASSWORD, "role": "user", "group_ids": [viewers]}
    )
    assert viewer.status_code in (200, 201), viewer.text
    read_only = await async_client.patch(
        f"{API}/{wait_id}", json={"note": "y"}, headers=await _login(async_client, "victor")
    )
    assert read_only.status_code == 403

    foreign = await async_client.patch(f"{API}/{other}", json={"note": "y"}, headers=farm["alice"])
    assert foreign.status_code == 404 and foreign.json()["detail"] == "Downtime wait not found"
    missing = await async_client.patch(f"{API}/999999", json={"note": "y"})
    assert missing.status_code == 404 and missing.json()["detail"] == "Downtime wait not found"
    assert (await _row(on, other)).note is None


async def test_a_calibration_runs_wait_links_no_archive_entry(async_client, on, printer_factory, archive_factory):
    printer = await printer_factory(name="A")
    listed = await archive_factory(printer.id, print_name="Bracket")
    calibration = await archive_factory(printer.id, print_name="Flow calibration", is_calibration=True)
    for archive, start, end in ((listed, T0, T1), (calibration, T2, T3)):
        await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=start, archive_id=archive.id)
        await downtime_waits.close_open(on, printer.id, at=end)
    await on.commit()

    items = (await async_client.get(API)).json()["items"]

    assert [(item["archive_id"], item["print_name"]) for item in items] == [
        (None, "Flow calibration"),
        (listed.id, "Bracket"),
    ]
    marked = await async_client.patch(f"{API}/{items[0]['id']}", json={"note": "x"})
    assert (marked.json()["archive_id"], marked.json()["print_name"]) == (None, "Flow calibration")


async def test_off_answers_404_extended_maintenance_off(async_client, db_session, printer_factory):
    a = await printer_factory(name="A")
    await _switch(db_session, True)
    wait_id = await _wait(db_session, a.id, T0, T1)
    await _switch(db_session, False)

    listed = await async_client.get(API)
    patched = await async_client.patch(f"{API}/{wait_id}", json={"note": "x"})

    for response in (listed, patched):
        assert response.status_code == 404
        assert response.json()["detail"]["error"] == "extended_maintenance_off"
    assert (await _row(db_session, wait_id)).note is None
