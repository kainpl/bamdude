"""A mixed-colour 3MF's print command maps every project slot (G01·Н spec §7, upstream #3901).

Bambu Studio sends -1 for every mix after the physical slots (a P3C capture: 31
entries for 5 physical slots and 26 mixes). We pad only the command being sent,
in ``bambu_mqtt.start_print`` after the routing guard, the ``use_ams``
reconciliation and the no-AMS ``-1 → 0`` swap; the plan, the job's options and
the queue row keep the plan's own mapping.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.printer_manager import PrinterManager
from backend.app.utils.mixed_filaments import pad_command_mapping
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME

ROOT = Path(__file__).resolve().parents[3]
UNMAPPED = {"ams_id": 255, "slot_id": 255}


class _Recorder:
    def __init__(self):
        self.sent: list[dict] = []

    def publish(self, topic, payload, qos=0):
        self.sent.append(json.loads(payload))


def _client(model: str = "X1C", *, ams: bool = True, frame: dict | None = None) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.0.2.10", serial_number="MIX00001", access_code="x", model=model)
    if frame is not None:
        client._process_message({"print": copy.deepcopy(frame)})
    if ams:
        client.state.raw_data["ams"] = {"ams": [{"id": "0", "tray": [{"id": str(i)} for i in range(4)]}]}
    client.state.connected = True
    client._client = _Recorder()
    return client


def _sent(client: BambuMQTTClient) -> dict:
    return client._client.sent[-1]["print"]


def test_pad_reaches_project_slots_and_caps_at_32():
    wire = [{"ams_id": 0, "slot_id": i} for i in range(4)] + [{"ams_id": 1, "slot_id": 0}]
    flat, wire_out = pad_command_mapping([0, 1, 2, 3, 4], wire, 31)
    assert flat == [0, 1, 2, 3, 4] + [-1] * 26
    assert wire_out == wire + [UNMAPPED] * 26

    flat, wire_out = pad_command_mapping([0, 1, 2, 3, 4], None, 40)
    assert len(flat) == 32 and wire_out is None

    # A mapping already as long (a capture from Studio) is never shortened.
    assert pad_command_mapping([0, 1, 2, 3], None, 3) == ([0, 1, 2, 3], None)


def test_file_without_mixes_is_unchanged():
    assert pad_command_mapping([0, 1], [UNMAPPED, UNMAPPED], None) == ([0, 1], [UNMAPPED, UNMAPPED])

    client = _client()
    assert client.start_print("job.3mf", ams_mapping=[0, 1])
    assert _sent(client)["ams_mapping"] == [0, 1]
    assert len(_sent(client)["ams_mapping2"]) == 2


def test_plan_and_queue_row_keep_the_unpadded_mapping():
    plan = [0, 1]
    client = _client()
    assert client.start_print("job.3mf", ams_mapping=plan, project_slots=4)
    command = _sent(client)
    assert command["ams_mapping"] == [0, 1, -1, -1]
    assert command["ams_mapping2"][2:] == [UNMAPPED, UNMAPPED]
    # The list the dispatcher passed (job.options["ams_mapping"], the queue row's copy) is the plan's own.
    assert plan == [0, 1]


@pytest.mark.parametrize("project_slots", [None, 3])
def test_use_ams_is_the_same_for_external_only_mapping(project_slots):
    """N9: the reconciliation reads the plan's mapping; the padding's -1 never turns an external print to the AMS."""
    client = _client()
    assert client.start_print("job.3mf", ams_mapping=[254], use_ams=True, project_slots=project_slots)
    command = _sent(client)
    assert command["use_ams"] is False
    assert len(command["ams_mapping"]) == (project_slots or 1)


def test_a_printer_without_ams_is_not_padded():
    """Spec §7: mixes cannot reach a printer without an AMS, and its command stays as it was (no -1 it rejects)."""
    client = _client(ams=False)
    assert client.start_print("job.3mf", ams_mapping=[255], use_ams=False, project_slots=3)
    command = _sent(client)
    assert command["ams_mapping"] == [0]
    assert "ams_mapping2" not in command


def test_direct_rack_padding_is_255_pairs():
    client = _client("H3C", ams=False, frame=H3C_FRAME)
    assert client.start_print("job.3mf", ams_mapping=[30], project_slots=3)
    command = _sent(client)
    assert command["ams_mapping"][1:] == [-1, -1]
    assert command["ams_mapping2"][1:] == [UNMAPPED, UNMAPPED]


def test_the_manager_forwards_project_slots():
    manager = PrinterManager.__new__(PrinterManager)
    manager._clients = {}
    manager.printer_life_is_current = lambda printer_id, life: True
    client = MagicMock()
    client.start_print.return_value = True
    manager._clients[1] = client
    assert manager.start_print(1, "job.3mf", project_slots=7)
    assert client.start_print.call_args.kwargs["project_slots"] == 7
    manager.start_print(1, "job.3mf")
    assert "project_slots" not in client.start_print.call_args.kwargs


def test_both_dispatch_start_commands_pass_project_slots():
    tree = ast.parse((ROOT / "backend/app/services/background_dispatch.py").read_text(encoding="utf-8"))
    starts = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "partial"
        and node.args
        and ast.unparse(node.args[0]) == "printer_manager.start_print"
    ]
    assert len(starts) == 2
    for call in starts:
        keyword = next((k for k in call.keywords if k.arg == "project_slots"), None)
        assert keyword is not None, f"start command at line {call.lineno} passes no project_slots"
        assert ast.unparse(keyword.value) == "project_slots"
    # Each is read from the uploaded file, through the source deadline (services/source_io).
    reads = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and ast.unparse(node.targets[0]) == "project_slots"
        and "source_probe" in ast.unparse(node.value)
        and "command_slot_count, Path(upload_file_path)" in ast.unparse(node.value)
    ]
    assert len(reads) == 2
