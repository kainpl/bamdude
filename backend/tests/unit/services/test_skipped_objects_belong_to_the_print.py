"""What a printer skips is the printer's report, kept for the whole print (upstream #3980).

A P1S sends ``s_obj`` only in a full status. Loading the running print's objects -- after a restart,
a reconnect, or when its 3MF arrives late -- must not empty what the printer has just reported; a new
print starts with none.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.services.archive import load_objects_from_archive_into_state
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.tests.unit.services.test_printable_objects_plate_scope import _make_3mf


@pytest.fixture
def client():
    return BambuMQTTClient(ip_address="192.0.2.1", serial_number="01P00A000000001", access_code="x", model="P1S")


def _frame(state: str, *, file: str = "a.gcode.3mf", subtask: str = "1", **more) -> dict:
    return {"command": "push_status", "gcode_state": state, "gcode_file": file, "subtask_id": subtask, **more}


def _start(client, subtask: str, **more):
    client._update_state(_frame("PREPARE", subtask=subtask))
    client._update_state(_frame("RUNNING", subtask=subtask, layer_num=1, **more))


def test_a_new_print_starts_with_nothing_skipped(client):
    _start(client, "1")
    client._update_state(_frame("RUNNING", s_obj=[101]))
    assert client.state.skipped_objects == [101]
    client._update_state(_frame("FINISH"))
    assert client.state.skipped_objects == [101]

    _start(client, "2")

    assert client.state.skipped_objects == []


def test_what_the_start_frame_itself_reports_stands(client):
    _start(client, "1")
    client._update_state(_frame("RUNNING", s_obj=[101]))
    client._update_state(_frame("FINISH"))

    _start(client, "2", s_obj=[7])

    assert client.state.skipped_objects == [7]


@pytest.mark.parametrize("is_retrigger", [True, False], ids=["picked-up-again", "file-arrived-late"])
def test_loading_the_running_prints_objects_keeps_the_printers_skips(tmp_path, is_retrigger):
    (tmp_path / "job.3mf").write_bytes(_make_3mf())
    state = SimpleNamespace(
        printable_objects={},
        printable_objects_bbox_all=None,
        printable_objects_approximate=False,
        skipped_objects=[101],
        skip_objects_supported=False,
    )
    archive = SimpleNamespace(id=7, file_path="job.3mf", plate_index=1, extra_data=None)
    with (
        patch("backend.app.core.config.settings.base_dir", tmp_path),
        patch("backend.app.services.printer_manager.printer_manager") as manager,
    ):
        manager.get_client.return_value = MagicMock(state=state)
        assert load_objects_from_archive_into_state(archive, printer_id=1, is_retrigger=is_retrigger)

    assert set(state.printable_objects) == {101, 102}
    assert state.skipped_objects == [101]
