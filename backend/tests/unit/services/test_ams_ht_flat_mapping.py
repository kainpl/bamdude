"""An AMS-HT tray in the mapping of a print started on the printer (upstream #3947).

The printer's reply to a print started on its screen gives an AMS-HT tray as
``ams_id * 4``: an X2D sent ``ams_mapping: [1, 512]`` for AMS 0 slot 1 and
AMS-HT 128. The global id of that tray is 128, so 512 named no tray: the
AMS-HT slot's grams went to nobody and its spool was left to its remain%
reading. The capture, the VP's slicer pick and every reader of a stored
mapping now give it as its unit id.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from backend.app.services import print_mapping_projection
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.usage_tracker import PrintSession, _active_sessions, persist_session, restore_session
from backend.app.services.virtual_printer.manager import _captured_ams_mapping
from backend.app.utils.tray_ids import ams_ht_from_flat_mapping


@pytest.fixture(autouse=True)
def _clean_memory():
    _active_sessions.clear()
    yield
    _active_sessions.clear()


class TestTheFold:
    def test_an_ams_ht_given_as_ams_id_times_4_becomes_its_unit_id(self):
        assert ams_ht_from_flat_mapping([1, 512]) == [1, 128]
        assert ams_ht_from_flat_mapping([516, 540]) == [129, 135]

    def test_every_other_value_is_kept(self):
        mapping = [0, 3, 15, 24, 28, 45, 128, 135, 247, 254, 255, -1, 513, 544, 508, True, None, "512"]
        assert ams_ht_from_flat_mapping(mapping) == mapping

    def test_anything_but_a_list_is_returned_as_it_is(self):
        assert ams_ht_from_flat_mapping(None) is None
        assert ams_ht_from_flat_mapping("[1, 512]") == "[1, 512]"


def _blank_client() -> BambuMQTTClient:
    client = BambuMQTTClient.__new__(BambuMQTTClient)
    client.serial_number = "X2D-SCREEN"
    client._captured_ams_mapping = None
    client._captured_print_param = None
    client._own_project_file_keys = {}

    class _State:
        current_project_url = None
        last_project_url = None

    client.state = _State()
    return client


class TestTheCapture:
    def test_a_screen_start_names_the_ams_ht_by_its_unit_id(self):
        client = _blank_client()
        client._handle_project_file_command(
            {
                "print": {
                    "command": "project_file",
                    "param": "Metadata/plate_1.gcode",
                    "ams_mapping": [1, 512],
                    "sequence_id": "2001",
                    "url": "file:///media/usb0/Star.gcode.3mf",
                    "result": "success",
                }
            }
        )
        assert client._captured_ams_mapping == [1, 128]

    def test_beside_ams_mapping2_too(self):
        client = _blank_client()
        client._handle_project_file_command(
            {
                "print": {
                    "command": "project_file",
                    "param": "Metadata/plate_1.gcode",
                    "ams_mapping": [1, 512],
                    "ams_mapping2": [{"ams_id": 0, "slot_id": 1}, {"ams_id": 128, "slot_id": 0}],
                    "sequence_id": "2002",
                    "url": "ftp://Star.gcode.3mf",
                    "result": "success",
                }
            }
        )
        assert client._captured_ams_mapping == [1, 128]

    def test_the_vp_keeps_the_slicers_pick_by_unit_id(self):
        stored = _captured_ams_mapping({"ams_mapping": [1, 512]}, dual_nozzle=True, vp_name="vp")
        assert json.loads(stored) == [1, 128]


class TestAStoredMapping:
    async def _persist_old_row(self, db, printer_id):
        """A row written before the fold, mid-print across the update."""
        session = PrintSession(
            printer_id=printer_id,
            print_name="Star",
            started_at=datetime(2026, 12, 10, 10, 18, 32, tzinfo=timezone.utc),
            tray_remain_start={(0, 1): 100, (128, 0): 57},
            tray_now_at_start=1,
            spool_assignments={(0, 1): 10, (128, 0): 13},
            ams_mapping=[1, 512],
        )
        await persist_session(db, session, [(1, 0)])
        _active_sessions.clear()

    @pytest.mark.asyncio
    async def test_the_restored_session_names_the_ams_ht_by_its_unit_id(self, db_session, printer_factory):
        printer = await printer_factory()
        await self._persist_old_row(db_session, printer.id)

        await restore_session(db_session, printer.id)

        assert _active_sessions[printer.id].ams_mapping == [1, 128]

    def test_the_card_projection_names_it_too(self):
        assert print_mapping_projection._clean([1, 512]) == [1, 128]
