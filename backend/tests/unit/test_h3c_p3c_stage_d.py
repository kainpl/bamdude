"""N01 stage D on H3C (N10) / P3C (N11): stopped-print share, rack runout codes — as Bambu Studio's catalogues say.

The runout families are read off Bambu Studio v02.09.02.62's HMS catalogues (``32X`` H3C,
``331`` P3C): the rack AMS is module ``2A`` (part ``2k`` / ``7k`` = slot k), a PrintTool's input
is unit ``Fx`` of module ``07`` (x = the input id, 255…247 = PrintTool 1…9).
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.hms_errors import classify_runout_ecode
from backend.app.utils.printer_models import progress_includes_start_sequence
from backend.app.utils.tray_split import CompletionSnapshot
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME, P3C_FRAME

# --- stopped-print share (§4) -------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("H3C", True),
        ("N10", True),
        ("Bambu Lab H3C", True),
        ("P3C", True),
        ("N11", True),
        ("Bambu Lab P3C", True),
        ("X1C", False),
        ("H2D", False),
        (None, False),
    ],
)
def test_the_h3c_and_p3c_percentages_count_their_start_sequence(model, expected):
    """Upstream measured an H3C at ~20 % on layer 0 and a P3C at 43 % on layer 73 of 240 (#3737)."""
    assert progress_includes_start_sequence(model) is expected


def _h3c(**kw) -> CompletionSnapshot:
    return CompletionSnapshot(progress_counts_start=True, **kw)


def test_an_h3c_share_is_its_layers_never_its_percentage():
    assert _h3c(progress=20.0, total_layers=100).progress_percent is None  # layer 0: nothing printed
    assert _h3c(layer_num=50, total_layers=100, progress=70.0).progress_percent == 50.0
    assert _h3c(captured_layer=25, total_layers=100, captured_progress=40.0).progress_percent == 25.0
    assert _h3c(layer_num=50, progress=70.0).progress_percent is None  # no layer count: unknown
    # A layer past the plate's count is no boundary (printed_bound) — not 100 %.
    assert _h3c(layer_num=150, total_layers=100, progress=99.0).progress_percent is None


def test_every_other_printer_keeps_the_percentage():
    assert CompletionSnapshot(layer_num=50, total_layers=100, progress=70.0).progress_percent == 70.0
    assert CompletionSnapshot.from_event({"terminal_progress": 30.0}).progress_percent == 30.0  # an older event


# --- the classifier (§7) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "kind", "scope", "slot", "tray", "transitional"),
    [
        ("2A00200000020001", "pause", "rack_slot", 0, None, False),
        ("2A00280000020001", "pause", "rack_slot", 8, None, False),
        ("2A00230000030002", "autoswitch", "rack_slot", 3, None, False),
        ("2A00230000030001", "pause", "rack_slot", 3, None, True),
        ("2A00260000020005", "pause", "rack_slot", 6, None, True),
        ("2A00740000020007", "pause", "rack_slot", 4, None, True),
        ("07FF200000020001", "external", "external", None, 255, False),
        ("07FE200000020001", "external", "external", None, 254, False),
        ("07F7200000020001", "external", "external", None, 247, False),
        ("07FA200000020005", "external", "external", None, 250, True),
        ("07FC200000030002", "autoswitch", "external", None, 252, False),
        ("07FD700000020007", "external", "external", None, 253, True),
        ("2A038011", "pause", "rack_slot", 3, None, False),
        ("2A08801A", "pause", "rack_slot", 8, None, False),
        ("2A028006", "ambiguous", "rack_slot", 2, None, False),
        ("07FD8011", "external", "external", None, 253, False),
        ("07F7801A", "external", "external", None, 247, False),
        ("07FF801A", "external", "external", None, 255, False),
        ("0700801A", "pause", "ams_unit", None, None, False),
        ("1803801A", "pause", "ams_unit", None, None, False),
    ],
)
def test_the_rack_families(code, kind, scope, slot, tray, transitional):
    m = classify_runout_ecode(code)
    assert m is not None, code
    assert (m.kind, m.scope, m.slot_in_unit, m.external_tray, m.transitional) == (kind, scope, slot, tray, transitional)


def test_2a_8006_is_ambiguous_on_both_rack_models():
    """P3C: "ran out or is not inserted"; H3C: "Failed to feed the filament into AMS 3H slot k" —
    one code, one rule: a timeline marker, never a zero correction."""
    assert classify_runout_ecode("2A008006").kind == "ambiguous"


@pytest.mark.parametrize(
    "code", ["07FF8006", "07F78006", "2A00290000020001", "2A0F8011", "07F6200000020001", "07FE700000020008"]
)
def test_what_is_not_a_runout(code):
    """07Fx8006 is a failed feed into PrintTool n; slot 9 / unit F6 do not exist; 07FE_7000_0008 is another fault."""
    assert classify_runout_ecode(code) is None


def test_an_ams_feed_failure_is_ambiguous_and_a_failed_unload_is_no_runout():
    """0700_7000_0002_0005 "Failed to feed the AMS A Slot 1 filament" (the newer catalogues, H3C /
    P3C included; "… the filament outside the AMS" on the X1 / P1) and 0700_7000_0002_0001 "Failed
    to pull out … from the extruder" were read as runouts since August — a failed feed then booked
    the old reel as empty once another was fitted (acceptance A1-01). The same rule as the rack's
    2A0k8006; part 70 does not name a slot on every model, so it stays the unit's."""
    feed = classify_runout_ecode("0700700000020005")
    assert (feed.kind, feed.scope, feed.slot_in_unit, feed.unit, feed.transitional) == (
        "ambiguous",
        "ams_unit",
        None,
        0,
        False,
    )
    assert classify_runout_ecode("0700700000020001") is None
    # The unit's own "put a new filament into the same slot" keeps its row.
    assert classify_runout_ecode("0700700000020007").kind == "pause"


def test_a_code_that_names_no_source_is_marked():
    assert classify_runout_ecode("07FF8030").names_source is False
    assert classify_runout_ecode("07FFC030").names_source is False
    assert classify_runout_ecode("07FF8011").names_source is True


# --- the resolver (§7) ----------------------------------------------------------------------


def _client(frame, model, tray_now=None) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.0.2.40", serial_number="RUNOUT01", access_code="x", model=model)
    client._process_message({"print": copy.deepcopy(frame)})
    if tray_now is not None:
        client.state.tray_now = tray_now
    return client


@pytest.mark.parametrize(
    ("frame", "model", "code", "expected"),
    [
        (H3C_FRAME, "H3C", "2A00250000020001", 28 + 5),
        (H3C_FRAME, "H3C", "2A08801A", 28 + 8),
        (P3C_FRAME, "P3C", "2A00260000020001", 37 + 6),
        (P3C_FRAME, "P3C", "2A00280000020001", None),  # the AMS 3P has seven slots
        (H3C_FRAME, "H3C", "07F7200000020001", 247),
        (H3C_FRAME, "H3C", "07FF8011", 255),
        (H3C_FRAME, "H3C", "07FF8030", None),  # "the filament specified in the slicer": no PrintTool named
        (P3C_FRAME, "P3C", "07F7200000020001", None),  # P3C has seven inputs: 249-255
        (P3C_FRAME, "P3C", "07F98011", 249),
    ],
)
def test_a_rack_runout_reaches_its_tray(frame, model, code, expected):
    client = _client(frame, model)
    assert client._resolve_runout_tray(classify_runout_ecode(code)) == expected


def test_a_rack_slot_code_on_another_printer_resolves_nothing():
    client = BambuMQTTClient(ip_address="192.0.2.41", serial_number="X1C00001", access_code="x", model="X1C")
    assert client._resolve_runout_tray(classify_runout_ecode("2A00250000020001")) is None


def test_the_loaded_tray_answers_a_generic_code_on_a_rack():
    client = _client(H3C_FRAME, "H3C", tray_now=28 + 4)
    assert client._resolve_runout_tray(classify_runout_ecode("03008004")) == 28 + 4


def test_an_ams_unit_code_is_not_the_rack_s():
    """07008011 names AMS A (its unit byte, acceptance R1-02 of the AMS-unit fix): on an H3C with
    only its rack it is no rack tray's — the rack reports its own as 2A0k8011."""
    client = _client(H3C_FRAME, "H3C", tray_now=28 + 4)
    assert client._resolve_runout_tray(classify_runout_ecode("07008011")) is None
    assert client._resolve_runout_tray(classify_runout_ecode("2A048011")) == 28 + 4


# --- the detector: one episode, one kind (§7, review D1-02) -----------------------------------


def _h2_runout_client(*codes) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.0.2.42", serial_number="H2D00001", access_code="x", model="H2D")
    client._was_running = True
    client._runout_seeded = True
    client.state.layer_num = 100
    client.state.total_layers = 400
    client.state.raw_data = {"ams": [], "vt_tray": [{"id": 254}, {"id": 255}]}
    client.state.hms_errors = [SimpleNamespace(full_code=c) for c in codes]
    client.on_usage_event = Mock()
    return client


def test_an_h2_external_runout_keeps_one_external_episode():
    """hms[] entries come before print_error and the first match decides the kind: the 16-char
    code must say ``external``, as its 8-char twin always has."""
    client = _h2_runout_client("07FF200000020001", "07FF8011")
    client._detect_runout_signals()
    client.on_usage_event.assert_called_once_with("runout", "external", 255, 100)


def test_a_rack_input_s_autoswitch_upgrades_the_episode_once():
    client = _client(H3C_FRAME, "H3C")
    client._was_running = True
    client._runout_seeded = True
    client.state.layer_num, client.state.total_layers = 80, 300
    client.on_usage_event = Mock()
    client.state.hms_errors = [SimpleNamespace(full_code="07FC200000020001")]
    client._detect_runout_signals()
    client.state.hms_errors = [SimpleNamespace(full_code="07FC200000030002")]
    client._detect_runout_signals()
    client._detect_runout_signals()
    assert [c.args[:3] for c in client.on_usage_event.call_args_list] == [
        ("runout", "external", 252),
        ("runout", "autoswitch", 252),
    ]


# --- HMS buttons (§6) -----------------------------------------------------------------------


def _actions_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "update_hms_actions.py"
    spec = importlib.util.spec_from_file_location("update_hms_actions", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_prefix_bucket_takes_only_its_own_device_s_rows():
    """A shipped action file carries ``device: "default"`` rows too; poured into the prefix they
    would answer from it and never reach ``default`` (review D1-03). Unknown ids are dropped."""
    script = _actions_script()
    rows = [
        {"ecode": "2A008011", "actions": [9, 6], "device": "32X"},
        {"ecode": "0300400C", "actions": [5], "device": "default"},
        {"ecode": "07FF8011", "actions": [75, 20], "device": "32X"},
    ]
    assert script._own_rows(rows, "32X") == {
        "2A008011": ["CONTINUE", "CHECK_ASSISTANT"],
        "07FF8011": ["AMS_RESUME_REMIND"],
    }


def test_the_rack_printers_and_the_a2l_have_their_own_buttons():
    from backend.app.services.hms_actions import _actions

    for prefix in ("26A", "32X", "331"):
        assert _actions.get(prefix), prefix
    known = {a.value for a in __import__("backend.app.services.hms_actions", fromlist=["HMSAction"]).HMSAction}
    for prefix in ("26A", "32X", "331"):
        for code, names in _actions[prefix].items():
            assert set(names) <= known, (prefix, code, names)


# --- the HMS catalogue (§5) ------------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["32X", "331"])
def test_the_rack_printers_catalogues_are_translated_whole(prefix):
    """The stage closes translated (review D1-04): every code of H3C / P3C has a Ukrainian text,
    and the catalogue's own word for a slot — «слот», never «лоток»."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "app" / "data" / "hms"
    english = json.loads((root / f"{prefix}.json").read_text(encoding="utf-8"))
    ukrainian = json.loads((root / "uk" / f"{prefix}.json").read_text(encoding="utf-8"))
    assert len(english) > 4000
    assert set(ukrainian) == set(english)
    assert all(text.strip() for text in ukrainian.values())
    assert not [code for code, text in ukrainian.items() if "лоток" in text.lower() or "лотк" in text.lower()]


def test_an_h3c_fault_is_described_by_its_own_catalogue():
    from backend.app.services.hms_catalogue import describe

    assert "AMS 3H" in describe("32X", "2A00280000020001", None, "en")
    assert "PrintTool" in describe("331", "07F9200000020001", None, "en")
