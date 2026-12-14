"""A support filament the slice weighs at 0.00 g but the slicer marks used (G03 §H1, C26, upstream #3939).

An X2D plate used a support filament for 1.56 mm: slice_info weighs it ``used_g="0.00"`` and marks
it ``directly_used="true"``. The mapping left it out ("Failed to get AMS mapping table"), and the
writers took the print for a single-filament one: the weighed slot was split over the support
tray's loads, and the remain% fallback charged the cleared support tray half a spool.

Here: the shared rule (``slice_filament_is_used``, ``fed_slots``), the readers that ask what the
plate needs (requirements, nozzle plan, plate lists, preview colours, the queue card), and the
writers -- one slot or several is asked of the FED slots, a 0 g slot the mapping names settles its
tray without ever taking its slot, and the tray_now fallback without a mapping stays on the
weighed slots.
"""

from __future__ import annotations

import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.app.models.printer_location  # noqa: F401 — resolves Printer's relationship
from backend.app.models.archive import PrintArchive
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services.filament_requirements import extract_filament_requirements, read_print_requirements
from backend.app.services.queue_times import filament_badge
from backend.app.services.threemf_parser_core import ThreeMFParser, parse_plates_from_3mf
from backend.app.utils.threemf_tools import extract_filament_usage_from_3mf, slice_filament_is_used
from backend.app.utils.usage_attribution import fed_slots

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("spoolman_charge_admitted")]

SUPPORT_PLATE = (
    '<filament id="1" type="PLA" color="#FFFFFF" used_g="5.58" used_m="1.76" directly_used="true"/>'
    '<filament id="2" type="PLA-S" color="#00FF00" used_g="0.00" used_m="0.00" '
    'used_for_object="false" used_for_support="true" directly_used="true"/>'
)
UNUSED_ZERO = '<filament id="3" type="ABS" color="#0000FF" used_g="0.00" used_m="0.00"/>'


def _write_3mf(path: Path, filaments: str) -> Path:
    config = (
        '<?xml version="1.0" encoding="utf-8"?><config><plate><metadata key="index" value="1"/>'
        f"{filaments}</plate></config>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", config)
        zf.writestr("Metadata/plate_1.gcode", "G1 X0\n")
    return path


# ── the rule ─────────────────────────────────────────────────────────────────


class TestTheRule:
    @pytest.mark.parametrize("flag", ["directly_used", "used_for_object", "used_for_support"])
    def test_any_one_flag_marks_a_0_g_filament_used(self, flag):
        from xml.etree.ElementTree import Element

        assert slice_filament_is_used(Element("filament", {"used_g": "0.00", flag: "true"}), 0.0)

    def test_a_0_g_filament_nothing_marks_is_unused(self):
        from xml.etree.ElementTree import Element

        assert not slice_filament_is_used(Element("filament", {"directly_used": "false"}), 0.0)
        assert slice_filament_is_used(Element("filament", {}), 0.5)

    @pytest.mark.parametrize("plate_id", [1, None])
    def test_each_usage_row_says_whether_the_slicer_uses_it(self, tmp_path, plate_id):
        f = _write_3mf(tmp_path / "plate.3mf", SUPPORT_PLATE + UNUSED_ZERO)

        usage = extract_filament_usage_from_3mf(f, plate_id)

        assert [(u["slot_id"], u["slicer_used"]) for u in usage] == [(1, True), (2, True), (3, False)]

    def test_fed_slots_are_the_weighed_and_the_marked(self):
        usage = [
            {"slot_id": 1, "used_g": 5.58, "slicer_used": True},
            {"slot_id": 3, "used_g": 0.0, "slicer_used": False},
            {"slot_id": 2, "used_g": 0.0, "slicer_used": True},
        ]
        assert [u["slot_id"] for u in fed_slots(usage)] == [1, 2]

    def test_a_slice_that_weighs_nothing_feeds_nothing_it_can_tell(self):
        assert fed_slots([{"slot_id": 1, "used_g": 0.0, "slicer_used": True}]) == []

    def test_a_row_stored_without_the_mark_keeps_the_weight_rule(self):
        """F8: a Spoolman tracking row stored before the mark."""
        assert [u["slot_id"] for u in fed_slots([{"slot_id": 1, "used_g": 5.0}, {"slot_id": 2, "used_g": 0.0}])] == [1]


# ── the readers that ask what the plate needs and shows ─────────────────────


class TestWhatThePlateNeeds:
    def test_the_requirements_list_the_support_filament(self, tmp_path):
        f = _write_3mf(tmp_path / "plate.3mf", SUPPORT_PLATE + UNUSED_ZERO)

        reqs = extract_filament_requirements(f, plate_id=1)

        assert [(r["slot_id"], r["type"]) for r in reqs] == [(1, "PLA"), (2, "PLA-S")]
        assert reqs[1]["used_grams"] == 0.0

    def test_the_routing_requirements_give_it_a_channel(self, tmp_path):
        f = _write_3mf(tmp_path / "plate.3mf", SUPPORT_PLATE + UNUSED_ZERO)

        result = read_print_requirements(f, 1)

        assert result.status == "ok", result
        assert [s["slot_id"] for s in result.used_filaments] == [1, 2]

    def test_the_plate_list_names_it_and_the_slot_list_marks_it(self, tmp_path):
        f = _write_3mf(tmp_path / "plate.3mf", SUPPORT_PLATE + UNUSED_ZERO)

        with zipfile.ZipFile(f) as zf:
            plates = parse_plates_from_3mf(zf)
        slots = ThreeMFParser(f, plate_number=1).parse()["filament_slots"]

        assert [x["slot_id"] for x in plates[0]["filaments"]] == [1, 2]
        assert [(x["slot_id"], x["slicer_used"]) for x in slots] == [(1, True), (2, True)]

    def test_the_archive_summary_stays_on_the_weighed_filaments(self, tmp_path):
        f = _write_3mf(tmp_path / "plate.3mf", SUPPORT_PLATE)

        meta = ThreeMFParser(f, plate_number=1).parse()

        assert meta["filament_type"] == "PLA"

    def test_the_queue_card_lists_it(self):
        badge = filament_badge(
            [
                {"type": "PLA", "color": "#FFFFFF", "used_g": 5.58, "slicer_used": True},
                {"type": "PLA-S", "color": "#00FF00", "used_g": 0.0, "slicer_used": True},
                {"type": "ABS", "color": "#0000FF", "used_g": 0.0, "slicer_used": False},
            ]
        )
        assert badge == ("PLA, PLA-S", "#FFFFFF,#00FF00")

    async def test_a_notification_lists_by_weight(self):
        """The per-slot line of a notification weighs: a 0 g support row is not a line of it."""
        from backend.app.services.notification_service import NotificationService

        captured: dict = {}

        async def _build(_db, _event, variables):
            captured.update(variables)
            raise RuntimeError("stop after the variables")

        service = NotificationService()
        archive_data = {
            "filament_slots": [
                {"slot_id": 1, "type": "PLA", "used_g": 5.6, "used_g_raw": 5.58, "slicer_used": True},
                {"slot_id": 2, "type": "PLA-S", "used_g": 0.0, "used_g_raw": 0.0, "slicer_used": True},
            ]
        }
        with (
            patch.object(service, "_run_is_silent", AsyncMock(return_value=False)),
            patch.object(service, "_get_providers_for_event", AsyncMock(return_value=[MagicMock()])),
            patch.object(service, "_add_submitter", AsyncMock()),
            patch.object(service, "_build_message_from_template", _build),
            pytest.raises(RuntimeError, match="stop after the variables"),
        ):
            await service.on_print_complete(1, "X2D", "completed", {}, AsyncMock(), archive_data=archive_data)

        assert captured["filament_details"] == "PLA: 5.6g"


# ── the writers ──────────────────────────────────────────────────────────────

MAIN, SUPPORT = 2, 5  # global trays: AMS0-T2 feeds slot 1, AMS1-T1 the support slot 2


async def _setup(db, printer_factory):
    printer = await printer_factory()
    archive = PrintArchive(
        printer_id=printer.id,
        filename="plate.gcode.3mf",
        print_name="plate",
        file_path="x/plate.gcode.3mf",
        file_size=1,
        status="completed",
    )
    db.add(archive)
    spools = {}
    for tray in (MAIN, SUPPORT):
        spool = Spool(material="PLA", subtype="Basic", brand=f"t{tray}", rgba="FFFFFFFF", label_weight=1000)
        db.add(spool)
        await db.flush()
        db.add(
            SpoolAssignment(
                spool_id=spool.id,
                printer_id=printer.id,
                ams_id=tray // 4,
                tray_id=tray % 4,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        spools[tray] = spool.id
    await db.commit()
    return printer.id, archive.id, spools


def _client(tray_change_log, tray_now=255):
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    client = BambuMQTTClient(ip_address="1.2.3.4", serial_number="C26", access_code="1")
    client.state.raw_data = {
        "ams": {
            "ams": [
                {"id": 0, "tray": [{"id": 2, "tray_type": "PLA", "tray_color": "FFFFFFFF"}]},
                {"id": 1, "tray": [{"id": 1, "tray_type": "PLA-S", "tray_color": "00FF00FF"}]},
            ]
        },
        "vt_tray": [{"id": 254}, {"id": 255}],
    }
    client.state.tray_change_log = list(tray_change_log)
    client.state.total_layers = 100
    client.state.layer_num = 100
    client.state.tray_now = tray_now
    return client


async def _internal(db, printer_id, archive_id, client, usage, *, ams_mapping):
    from backend.app.services.usage_tracker import _track_from_3mf
    from backend.app.utils.tray_split import CompletionSnapshot

    handled: set[tuple[int, int]] = set()
    uncharged: list = []
    with patch("backend.app.services.usage_tracker._warn_if_low_stock", AsyncMock()):
        result = await _track_from_3mf(
            printer_id=printer_id,
            archive_id=archive_id,
            status="completed",
            print_name="plate",
            handled_trays=handled,
            printer_manager=SimpleNamespace(get_status=lambda _pid: client.state),
            db=db,
            ams_mapping=ams_mapping,
            file_analysis=SimpleNamespace(filament_usage=usage, layer_usage=None, filament_properties={}),
            analysis_attempted=True,
            uncharged=uncharged,
            journal_events=[],
            completion=CompletionSnapshot(layer_num=100, total_layers=100),
        )
    charged: dict[int, float] = {}
    for row in result:
        charged[row["spool_id"]] = round(charged.get(row["spool_id"], 0) + row["weight_used"], 1)
    return charged, handled


SUPPORT_USAGE = [
    {"slot_id": 1, "used_g": 10.0, "slicer_used": True},
    {"slot_id": 2, "used_g": 0.0, "slicer_used": True},
]
# The support tray's loads are in the chronology: the weighed slot is not split over them.
SUPPORT_LOADS = [(MAIN, 0), (SUPPORT, 40), (MAIN, 41), (SUPPORT, 70), (MAIN, 71)]


class TestTheInternalWriter:
    async def test_the_weighed_slot_is_not_split_over_the_support_trays_loads(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, handled = await _internal(
            db_session, printer_id, archive_id, _client(SUPPORT_LOADS), SUPPORT_USAGE, ams_mapping=[MAIN, SUPPORT]
        )

        assert charged == {spools[MAIN]: 10.0}
        assert (SUPPORT // 4, SUPPORT % 4) in handled  # settled: the remain% fallback leaves it alone

    async def test_a_0_g_row_the_slicer_does_not_mark_settles_nothing(self, db_session, printer_factory):
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        usage = [{"slot_id": 1, "used_g": 10.0, "slicer_used": True}, {"slot_id": 2, "used_g": 0.0}]

        charged, handled = await _internal(
            db_session, printer_id, archive_id, _client([(MAIN, 0)]), usage, ams_mapping=[MAIN, SUPPORT]
        )

        assert charged == {spools[MAIN]: 10.0}
        assert (SUPPORT // 4, SUPPORT % 4) not in handled

    async def test_the_mark_never_takes_the_slot_another_plate_weighs(self, db_session, printer_factory):
        """The plate unknown, every plate's rows are listed: slot 2 is 0 g on one, 4 g on another."""
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        usage = [
            {"slot_id": 2, "used_g": 0.0, "slicer_used": True},
            {"slot_id": 1, "used_g": 10.0, "slicer_used": True},
            {"slot_id": 2, "used_g": 4.0, "slicer_used": True},
        ]

        charged, _handled = await _internal(
            db_session, printer_id, archive_id, _client([(MAIN, 0)]), usage, ams_mapping=[MAIN, SUPPORT]
        )

        assert charged == {spools[MAIN]: 10.0, spools[SUPPORT]: 4.0}

    async def test_without_a_mapping_the_weighed_slot_takes_tray_now(self, db_session, printer_factory):
        """r5 N-L1: the tray_now fallback of a print with no mapping stays on the weighed slots."""
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)

        charged, handled = await _internal(
            db_session, printer_id, archive_id, _client([], tray_now=MAIN), SUPPORT_USAGE, ams_mapping=None
        )

        assert charged == {spools[MAIN]: 10.0}
        assert (SUPPORT // 4, SUPPORT % 4) not in handled  # never settled on the tray_now override

    async def test_a_tray_only_the_position_names_is_never_settled(self, db_session, printer_factory):
        """r1 M25: the mapping names slot 1's tray only; slot 2's by position is a guess — left open."""
        printer_id, archive_id, spools = await _setup(db_session, printer_factory)
        client = _client([(MAIN, 0)])
        client.state.raw_data["ams"] = client.state.raw_data["ams"]["ams"]  # the client's own list form

        charged, handled = await _internal(
            db_session, printer_id, archive_id, client, SUPPORT_USAGE, ams_mapping=[MAIN]
        )

        assert charged == {spools[MAIN]: 10.0}
        assert (SUPPORT // 4, SUPPORT % 4) not in handled


class TestTheSpoolmanWriter:
    async def test_the_weighed_slot_is_not_split_and_the_support_tray_is_settled(self):
        from backend.app.services.spoolman_tracking import report_usage
        from backend.app.utils.tray_split import CompletionSnapshot
        from backend.tests.unit.services.test_spoolman_tray_split import _AsyncCtx, _make_db

        tracking = SimpleNamespace(
            filament_usage=[dict(u) for u in SUPPORT_USAGE],
            ams_trays={
                MAIN: {"tray_uuid": "AAAA", "tag_uid": "", "tray_type": "PLA"},
                SUPPORT: {"tray_uuid": "BBBB", "tag_uid": "", "tray_type": "PLA-S"},
            },
            slot_to_tray=[MAIN, SUPPORT],
            tray_remain_start={
                "0-2": {"remain": 80, "tray_uuid": "AAAA"},
                "1-1": {"remain": 51, "tray_uuid": "BBBB"},  # the firmware clears it to 0
            },
            layer_usage={},
            filament_properties={},
        )
        client = AsyncMock()
        client.find_spool_by_tag = AsyncMock(
            side_effect=lambda tag: {"AAAA": {"id": 8, "filament": {}}, "BBBB": {"id": 7, "filament": {}}}.get(tag)
        )
        client.use_spool = AsyncMock()
        status = SimpleNamespace(
            tray_change_log=list(SUPPORT_LOADS),
            total_layers=100,
            layer_num=100,
            raw_data={
                "ams": [
                    {"id": 0, "tray": [{"id": 2, "tray_uuid": "AAAA", "remain": 79}]},
                    {"id": 1, "tray": [{"id": 1, "tray_uuid": "BBBB", "remain": 0}]},
                ]
            },
        )
        pm = MagicMock()
        pm.get_status.return_value = status
        with (
            patch("backend.app.services.spoolman_tracking.async_session", lambda: _AsyncCtx(_make_db(tracking))),
            patch("backend.app.api.routes.settings.get_setting", AsyncMock(return_value="true")),
            patch(
                "backend.app.services.spoolman_tracking._get_spoolman_client_with_fallback",
                AsyncMock(return_value=client),
            ),
            patch("backend.app.services.spoolman_tracking._get_printer_serial", AsyncMock(return_value="SERIAL")),
            patch("backend.app.services.spoolman_tracking._load_journal_events", AsyncMock(return_value=[])),
            patch("backend.app.services.spoolman_tracking._apply_spool_colors_to_archive", AsyncMock()),
            patch("backend.app.services.spoolman_tracking._apply_spool_types_to_archive", AsyncMock()),
            patch("backend.app.services.printer_manager.printer_manager", pm),
        ):
            await report_usage(
                printer_id=1, archive_id=143, completion=CompletionSnapshot(layer_num=100, total_layers=100)
            )

        assert {c.args[0]: round(c.args[1], 2) for c in client.use_spool.await_args_list} == {8: 10.0}
