"""A queue add that leaves print options out takes them from the caller's saved print profile (upstream #4086).

The print dialog always sends every option. A slicer plugin or a script sends the file and the printer, and
its jobs were printed with built-in defaults: no timelapse, whatever the person had saved.
"""

import json

import pytest
from sqlalchemy import select

from backend.app.core.auth import generate_api_key
from backend.app.core.permissions import Permission
from backend.app.models.api_key import APIKey
from backend.app.models.group import Group
from backend.app.models.library import LibraryFile
from backend.app.models.macro import Macro
from backend.app.models.print_options_preference import PrintOptionsPreference
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.tests.auth_helpers import bind_test_key, mint_test_access
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.test_project_filament_routing import FILAMENT, target_for

pytestmark = pytest.mark.integration

SAVED = {
    "print_options": {
        "bed_levelling": "auto",
        "flow_cali": "off",
        "layer_inspect": True,
        "timelapse": True,
        "timelapse_storage": "external",
        "mesh_mode_fast_check": False,
        "gcode_injection": True,
        "nozzle_offset_cali": "off",
    },
    "swap_macros": {"execute": False, "events": []},
}


@pytest.fixture
async def desk(db_session, tmp_path):
    """A sliced file, a P1P, a person with a saved profile for it and that person's API key."""
    path = write_routing_3mf(tmp_path / "part.gcode.3mf", {1: FILAMENT})
    file = LibraryFile(
        filename=path.name,
        file_path=str(path),
        file_size=path.stat().st_size,
        file_type="gcode",
        file_metadata={"has_gcode": True, "sliced_for_model": "P1P"},
    )
    group = Group(
        name="queue only",
        permissions=[p.value for p in (Permission.QUEUE_CREATE, Permission.QUEUE_REORDER, Permission.LIBRARY_READ_ALL)],
    )
    person = User(username="halyna", role="user", is_active=True, password_hash="unused", groups=[group])
    other = User(username="taras", role="user", is_active=True, password_hash="unused", groups=[group])
    db_session.add_all([file, person, other])
    await db_session.commit()
    printer_id = (await target_for(db_session, "printer"))["printer_id"]
    db_session.add(PrintOptionsPreference(user_id=person.id, printer_model="P1P", options=SAVED))
    raw, key_hash, key_prefix = generate_api_key()
    key = APIKey(name="plugin", key_hash=key_hash, key_prefix=key_prefix, enabled=True, can_queue=True)
    await bind_test_key(db_session, key, person)
    db_session.add(key)
    await db_session.commit()

    async def jwt(name):
        return {"Authorization": f"Bearer {await mint_test_access(db_session, username=name)}"}

    return {
        "body": {"queue_id": printer_id, "library_file_id": file.id},
        "printer_id": printer_id,
        "key": {"X-API-Key": raw},
        "person": await jwt("halyna"),
        "other": await jwt("taras"),
    }


async def _rows(db, answer) -> list[PrintQueueItem]:
    assert answer.status_code == 200, answer.text
    db.expire_all()
    return list((await db.scalars(select(PrintQueueItem).order_by(PrintQueueItem.id))).all())


@pytest.mark.parametrize("who", ["key", "person"])
async def test_options_left_out_take_the_saved_profile(committing_client, db_session, desk, who):
    (row,) = await _rows(
        db_session, await committing_client.post("/api/v1/queue/", json=desk["body"], headers=desk[who])
    )

    assert (row.bed_levelling_mode, row.flow_cali_mode, row.nozzle_offset_cali_mode) == ("auto", "off", "off")
    assert (row.timelapse, row.timelapse_storage, row.layer_inspect) == (True, "external", True)
    assert (row.mesh_mode_fast_check, row.gcode_injection, row.execute_swap_macros) == (False, True, False)


async def test_an_option_that_was_sent_stands(committing_client, db_session, desk):
    body = {**desk["body"], "timelapse": False, "flow_cali": "on"}
    (row,) = await _rows(db_session, await committing_client.post("/api/v1/queue/", json=body, headers=desk["key"]))

    assert (row.timelapse, row.flow_cali_mode) == (False, "on")
    assert (row.layer_inspect, row.bed_levelling_mode) == (True, "auto")


async def test_without_a_saved_profile_the_built_in_defaults_stand(committing_client, db_session, desk):
    (row,) = await _rows(
        db_session, await committing_client.post("/api/v1/queue/", json=desk["body"], headers=desk["other"])
    )

    assert (row.bed_levelling_mode, row.flow_cali_mode, row.timelapse) == ("on", "on", False)
    assert row.selected_macro_ids is None


async def test_one_half_of_the_swap_choice_is_the_whole_choice(committing_client, db_session, desk):
    """``execute`` and ``events`` are one answer: a request that names either is not completed from the profile."""
    saved = {**SAVED, "swap_macros": {"execute": True, "events": ["swap_mode_start"]}}
    pref = await db_session.scalar(select(PrintOptionsPreference))
    pref.options = saved
    printer = await db_session.get(Printer, desk["printer_id"])
    printer.swap_mode_enabled = True
    await db_session.commit()

    body = {**desk["body"], "execute_swap_macros": False}
    (row,) = await _rows(db_session, await committing_client.post("/api/v1/queue/", json=body, headers=desk["key"]))

    assert (row.execute_swap_macros, row.swap_macro_events) == (False, None)


async def test_the_event_macros_are_the_ones_the_dialog_would_tick(committing_client, db_session, desk):
    db_session.add_all(
        [
            Macro(name="light on", event="print_started", printer_models='["P1P"]', enabled=True, gcode="M960 S4 P1"),
            Macro(name="beep", event="print_finished", printer_models='["P1P"]', enabled=True, gcode="M300"),
        ]
    )
    await db_session.flush()
    light, beep = (await db_session.scalars(select(Macro.id).where(Macro.name.in_(["light on", "beep"])))).all()
    pref = await db_session.scalar(select(PrintOptionsPreference))
    pref.options = {**SAVED, "event_macros": {"deselected_ids": [beep]}}
    await db_session.commit()

    (row,) = await _rows(
        db_session, await committing_client.post("/api/v1/queue/", json=desk["body"], headers=desk["key"])
    )

    chosen = json.loads(row.selected_macro_ids)
    assert light in chosen and beep not in chosen


async def test_a_next_block_takes_it_for_every_plate(committing_client, db_session, desk):
    entry = {**desk["body"], "enqueue_position": "next"}
    rows = await _rows(
        db_session,
        await committing_client.post(
            "/api/v1/queue/next-block", json={"items": [entry, {**entry, "timelapse": False}]}, headers=desk["key"]
        ),
    )

    assert [row.timelapse for row in rows] == [True, False]
    assert {row.bed_levelling_mode for row in rows} == {"auto"}
