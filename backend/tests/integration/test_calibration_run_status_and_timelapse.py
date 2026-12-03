"""The live card and the send of a calibration print's run.

Step 7 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4): every
status producer pairs ``current_run_listed`` with ``current_archive_id`` (the REST single and
batch reads from the row in their bounded statements, the socket from the binding, the live
projection as it passes the id); a calibration print never records a timelapse, decided at
the send whatever its queue row says.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.app.api.routes.printers import get_printer_status, get_printer_status_batch
from backend.app.services.bambu_mqtt import PrinterState
from backend.app.services.print_run_binding import bind_print_run, discard_print_run


def _running() -> PrinterState:
    state = PrinterState()
    state.state = "RUNNING"
    state.connected = True
    state.subtask_id = ""
    return state


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rest_single_and_batch_pair_the_fact_with_the_id(printer_factory, archive_factory, db_session):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    calibrating = await printer_factory(name="Calibrating")
    printing = await printer_factory(name="Printing")
    cali = await archive_factory(calibrating.id, status="printing", created_at=now, is_calibration=True)
    regular = await archive_factory(printing.id, status="printing", created_at=now)
    states = {calibrating.id: _running(), printing.id: _running()}

    with patch("backend.app.api.routes.printers.printer_manager") as pm:
        pm.get_status.side_effect = states.get
        pm.is_awaiting_plate_clear.return_value = False
        single = await get_printer_status(calibrating.id, None, db_session)
        batch = await get_printer_status_batch([calibrating.id, printing.id], None, db_session)

    assert (single.current_archive_id, single.current_run_listed) == (cali.id, False)
    assert (batch[calibrating.id].current_archive_id, batch[calibrating.id].current_run_listed) == (cali.id, False)
    assert (batch[printing.id].current_archive_id, batch[printing.id].current_run_listed) == (regular.id, True)


def test_the_socket_pairs_the_fact_from_the_binding():
    from backend.app.services.printer_manager import printer_manager, printer_state_to_dict

    bind_print_run(printer_manager, printer_id=991_401, archive_id=991_402, listed=False)
    try:
        data = printer_state_to_dict(_running(), printer_id=991_401)
    finally:
        discard_print_run(printer_manager, 991_401, 991_402)
    assert (data["current_archive_id"], data["current_run_listed"]) == (991_402, False)

    idle = PrinterState()
    idle.state = "IDLE"
    idle_data = printer_state_to_dict(idle, printer_id=991_401)
    assert idle_data["current_archive_id"] is None and idle_data["current_run_listed"] is None


def test_a_calibration_print_never_records_a_timelapse():
    from backend.app.services.background_dispatch import _timelapse_or_off

    with patch("backend.app.services.printer_manager.printer_manager.get_client") as client:
        client.return_value = None  # would otherwise keep what was requested
        assert _timelapse_or_off(1, SimpleNamespace(model="X2D"), True, calibration=True) is False
        assert _timelapse_or_off(1, SimpleNamespace(model="X2D"), True, calibration=False) is True
