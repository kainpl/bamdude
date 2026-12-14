"""A spool's own preset over a Bambu tag's profile (C33, upstream #3514; spec g03 §P).

The decision is upstream's state machine, ported as is; what is sent is our slot plan,
the one the manual assign publishes. These tests hold both halves: when to decide, and
what counts as the spool's own preset.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from backend.app.models.printer import Printer
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.user_filament import UserFilamentPreset
from backend.app.services import tag_preset
from backend.app.services.printer_manager import printer_manager
from backend.app.services.slot_assignment import SlotAssignmentPlan

TAG_UID = "A1B2C3D4E5F60718"
TRAY_UUID = "0123456789ABCDEF0123456789ABCDEF"


@pytest.fixture(autouse=True)
def _fresh_process():
    tag_preset._seen.clear()
    yield
    tag_preset._seen.clear()


def _plan(**kw) -> SlotAssignmentPlan:
    base = {"tray_info_idx": "GFG99", "setting_id": "GFSG99", "tray_type": "PETG", "tray_color": "FF0000FF"}
    base.update(kw)
    return SlotAssignmentPlan(**base)


# ── what counts as the spool's own preset ────────────────────────────────────


class TestDiffers:
    def test_another_filament_is_sent(self):
        assert tag_preset.differs(_plan(), "GFG00") == "GFG99"

    def test_the_tags_own_filament_is_not(self):
        assert tag_preset.differs(_plan(tray_info_idx="GFG00", setting_id="GFSG00"), "GFG00") == ""

    @pytest.mark.parametrize("setting_id", ["PFUS9ac902733670a9", "PFCN0001"])
    def test_a_users_or_shared_copy_of_the_same_filament_is_sent(self, setting_id):
        """The most common #3514 case: a tuned copy keeps the filament id the tag sets."""
        assert tag_preset.differs(_plan(tray_info_idx="GFA01", setting_id=setting_id), "GFA01") == "GFA01"

    def test_bambus_own_preset_of_another_form_is_not_a_copy(self):
        """Bambu's presets do not all follow GFxxx -> GFSxxx (#3387): the prefix is the test."""
        assert tag_preset.differs(_plan(tray_info_idx="GFA00", setting_id="GFSA04_10"), "GFA00") == ""

    def test_a_stand_in_for_the_material_is_no_preset_of_its_own(self):
        assert tag_preset.differs(_plan(stand_in=True), "GFG00") == ""

    @pytest.mark.parametrize("degraded", ["family_unresolved", "user_preset_unsupported"])
    def test_a_degraded_plan_would_only_put_a_generic_over_the_tag(self, degraded):
        assert tag_preset.differs(_plan(tray_info_idx="GFL99", degraded=degraded), "GFA00") == ""

    def test_the_comparison_ignores_case_and_spaces(self):
        assert tag_preset.differs(_plan(tray_info_idx="GFG00"), " gfg00 ") == ""


# ── when to decide (upstream's state machine) ────────────────────────────────

KEY = (1, 0, 2)


def _decide(idx: str, *, new_load: bool = False, tag_read: bool = False, spool: str = "inventory:7") -> bool:
    return tag_preset._should_decide(KEY, spool, idx, new_load, tag_read)


class TestWhenToDecide:
    def test_a_load_by_tag_decides(self):
        assert _decide("GFG00", new_load=True)

    def test_the_first_report_after_a_restart_does_not(self):
        """The slot was set before; what was picked for it since stays."""
        assert not _decide("GFG99")

    def test_the_same_report_again_does_not(self):
        assert _decide("GFG00", new_load=True)
        assert not _decide("GFG00")

    def test_a_filament_picked_for_the_slot_in_the_slicer_stays(self):
        assert _decide("GFG00", new_load=True)
        tag_preset._sent(KEY, True, "GFG99")
        assert not _decide("GFG99")  # the printer's answer: the new baseline
        assert not _decide("P4d6a1c2")  # picked in the slicer
        assert not _decide("GFL99")  # picked on the printer -- not the tag's own id

    def test_the_tags_profile_back_decides(self):
        assert _decide("GFG00", new_load=True)
        tag_preset._sent(KEY, True, "GFG99")
        assert not _decide("GFG99")
        assert _decide("GFG00")  # a reload / re-read put the tag's profile back

    def test_the_printers_answer_does_not_trigger_again(self):
        """The printer may answer with another id than the one sent (a calibration entry)."""
        assert _decide("GFG00", new_load=True)
        tag_preset._sent(KEY, True, "GFG99")
        assert not _decide("GFG00")  # a report from before the printer applied the send
        assert not _decide("P1a2b3c4")  # its answer
        assert not _decide("P1a2b3c4")

    def test_before_any_load_only_one_of_bambus_ids_can_be_the_tag(self):
        assert not _decide("GFG99")  # after a restart
        assert not _decide("P4d6a1c2")
        assert _decide("GFG00")

    def test_an_empty_report_makes_the_next_load_a_change(self):
        assert not _decide("GFG99")  # after a restart: not decided
        tag_preset.forget_empty_slots(1, [{"id": 0, "tray": [{"id": 2, "tray_type": ""}]}])
        assert _decide("GFG00")

    def test_a_slot_empty_since_the_start_counts_a_kept_assignment_as_a_load(self):
        tag_preset.forget_empty_slots(1, [{"id": 0, "tray": [{"id": 2, "tray_type": ""}]}])
        assert _decide("GFG00")

    def test_a_send_that_did_not_reach_the_printer_is_decided_again(self):
        assert _decide("GFG00", new_load=True)
        tag_preset._sent(KEY, False)
        assert _decide("GFG00")

    def test_a_re_read_decides_on_the_same_id(self):
        """The spool may have been given its preset while the slot was already on the tag's profile."""
        assert not _decide("GFG00")  # first sight after a restart
        assert _decide("GFG00", tag_read=True)

    def test_a_re_read_still_running_is_decided_by_the_report_that_brings_the_tag_back(self):
        assert _decide("GFG00", new_load=True)
        tag_preset._sent(KEY, True, "GFG99")
        assert not _decide("GFG99")
        assert not _decide("GFG99", tag_read=True)
        assert _decide("GFG00")

    def test_another_spool_in_the_slot_starts_over(self):
        assert _decide("GFG00", new_load=True)
        assert _decide("GFG00", new_load=True, spool="inventory:8")
        assert not _decide("GFG00", spool="inventory:9")  # not a load: nothing seen of it


# ── the inventory path, on the real slot plan and publish ────────────────────

TAG_TRAY = {
    "id": 1,
    "state": 11,
    "tray_type": "PETG",
    "tray_color": "FF0000FF",
    "tray_info_idx": "GFG00",
    "tag_uid": TAG_UID,
    "tray_uuid": TRAY_UUID,
}


async def _fixture(db_session, *, policy=None, manual_multi_color=None, **spool_fields):
    printer = Printer(
        name="P1S",
        serial_number="01P00A000000002",
        ip_address="192.168.1.51",
        access_code="12345678",
        model="P1S",
        ams_policies={"backup_compatibility": policy} if policy else {},
    )
    fields = {"material": "PETG", "brand": "Generic", "rgba": "00FF00FF", "label_weight": 1000}
    fields.update(spool_fields)
    spool = Spool(tag_uid=TAG_UID, tray_uuid=TRAY_UUID, **fields)
    db_session.add_all([printer, spool])
    await db_session.commit()
    db_session.add(
        SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=0, tray_id=1, fingerprint_type="PETG")
    )
    await db_session.commit()
    state = SimpleNamespace(
        nozzles=[],
        ams_extruder_map={},
        support_user_preset=True,
        nozzle_volume_type="standard",
        raw_data={"ams": [{"id": 0, "tray": [TAG_TRAY]}]},
    )
    if manual_multi_color is None:
        client = MagicMock()
        client.ams_set_filament_setting.return_value = True
    else:
        from backend.app.services.bambu_mqtt import BambuMQTTClient

        client = BambuMQTTClient(ip_address="10.0.0.1", serial_number="P1S3514", access_code="c", model="P1S")
        client._client = MagicMock()
        client.state.connected = True
        client.state.manual_multi_color = manual_multi_color
    return printer, spool, state, client


async def _apply(db_session, printer, spool, state, client, *, tray=TAG_TRAY, new_load=True, owner_identity=None):
    with (
        patch.object(printer_manager, "get_client", return_value=client),
        patch.object(printer_manager, "get_status", return_value=state),
        patch.object(printer_manager, "get_model", return_value="P1S"),
        patch(
            "backend.app.services.calibration_service.apply_active_calibration_to_slot",
            new=AsyncMock(return_value=(False, None)),
        ) as cali,
        patch("backend.app.core.websocket.ws_manager.broadcast", new=AsyncMock()) as broadcast,
    ):
        sent = await tag_preset.apply_internal_spool_preset(
            db_session,
            printer_id=printer.id,
            ams_id=0,
            tray_id=1,
            spool=spool,
            current_tray=tray,
            new_load=new_load,
            owner_identity=owner_identity,
        )
    return sent, cali, broadcast


@pytest.mark.asyncio
async def test_another_filament_goes_out_as_a_manual_assign_would_send_it(db_session):
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG99")
    sent, cali, broadcast = await _apply(db_session, printer, spool, state, client)
    assert sent is True
    payload = client.ams_set_filament_setting.call_args.kwargs
    assert (payload["ams_id"], payload["tray_id"], payload["tray_info_idx"]) == (0, 1, "GFG99")
    cali.assert_awaited_once()  # its K-profile with it
    broadcast.assert_awaited_once()  # the slot card reads the new preset


@pytest.mark.asyncio
@pytest.mark.parametrize("printing", ["RUNNING", "PAUSE"])
async def test_never_into_the_slot_a_running_print_feeds_from(db_session, printing):
    """Asked by the service itself, so every door has it: the tag link and Re-read RFID as
    well as the AMS pass (consilium r7, R7-M2). The load waits for the print (r8, R8-L2)."""
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG99")
    state.state, state.tray_now = printing, 1  # AMS 0, tray 1
    sent, cali, broadcast = await _apply(db_session, printer, spool, state, client)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()
    cali.assert_not_awaited()
    broadcast.assert_not_awaited()

    # Every report of the print holds it, as an ordinary report, ...
    await _apply(db_session, printer, spool, state, client, new_load=False)
    client.ams_set_filament_setting.assert_not_called()
    # ... and the first report after the print sends it.
    state.state = "FINISH"
    sent, _, _ = await _apply(db_session, printer, spool, state, client, new_load=False)
    assert sent is True
    assert client.ams_set_filament_setting.call_args.kwargs["tray_info_idx"] == "GFG99"


@pytest.mark.asyncio
async def test_a_load_held_by_the_print_is_forgotten_by_a_restart(db_session):
    """The first report after a restart decides nothing (P1), a held load included."""
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG99")
    state.state, state.tray_now = "RUNNING", 1
    await _apply(db_session, printer, spool, state, client)
    tag_preset._seen.clear()  # BamDude restarted
    state.state = "FINISH"
    sent, _, _ = await _apply(db_session, printer, spool, state, client, new_load=False)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_an_ordinary_report_of_a_fed_slot_is_not_recorded(db_session):
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG99")
    state.state, state.tray_now = "RUNNING", 1
    await _apply(db_session, printer, spool, state, client, new_load=False)
    assert (printer.id, 0, 1) not in tag_preset._seen


@pytest.mark.asyncio
async def test_a_slot_a_running_print_does_not_feed_from_still_gets_it(db_session):
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG99")
    state.state, state.tray_now = "RUNNING", 0
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is True


@pytest.mark.asyncio
async def test_the_tags_own_filament_sends_nothing(db_session):
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG00")
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_a_spool_with_no_preset_of_its_own_keeps_the_tags_profile(db_session):
    printer, spool, state, client = await _fixture(db_session)
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_a_family_nobody_knows_sends_nothing(db_session):
    """Degraded to a generic: worse than the tag's real profile."""
    printer, spool, state, client = await _fixture(db_session, filament_family_id="P0000dead")
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_a_restart_sends_nothing(db_session):
    printer, spool, state, client = await _fixture(db_session, filament_family_id="GFG99")
    sent, _, _ = await _apply(db_session, printer, spool, state, client, new_load=False)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_a_tuned_copy_of_the_tags_own_filament_is_sent(db_session):
    """A stored PFUS preset of GFG00 keeps the filament id the tag sets; it is still the spool's own."""
    db_session.add(
        UserFilamentPreset(
            owner_user_id=None,
            ecosystem="bambu",
            source="cloud_bambu",
            cloud_id="PFUS3514copy",
            name="My PETG Basic",
            family_filament_id="GFG00",
            filament_type="PETG",
        )
    )
    printer, spool, state, client = await _fixture(db_session, slicer_filament="PFUS3514copy")
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is True
    payload = client.ams_set_filament_setting.call_args.kwargs
    assert (payload["tray_info_idx"], payload["setting_id"]) == ("GFG00", "PFUS3514copy")


@pytest.mark.asyncio
async def test_a_preset_of_one_owner_resolves_as_that_owner_and_the_assignment_keeps_it(db_session):
    from backend.app.core.permissions import Permission
    from backend.tests.integration.test_api_key_owner_authority import _user

    owner = await _user(db_session, "c33-owner", [Permission.CLOUD_AUTH.value])
    db_session.add(
        UserFilamentPreset(
            owner_user_id=owner.id,
            ecosystem="bambu",
            source="cloud_bambu",
            cloud_id="PFUS3514own",
            name="Owner's PETG",
            family_filament_id="GFG00",
            filament_type="PETG",
        )
    )
    printer, spool, state, client = await _fixture(db_session, slicer_filament="PFUS3514own")
    assert await tag_preset.preset_owner(db_session, spool) == (True, owner.account_identity)
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is True
    assert client.ams_set_filament_setting.call_args.kwargs["setting_id"] == "PFUS3514own"
    row = (
        await db_session.execute(
            select(SpoolAssignment.preset_owner_identity).where(SpoolAssignment.printer_id == printer.id)
        )
    ).scalar_one()
    assert row == owner.account_identity


@pytest.mark.asyncio
async def test_a_preset_of_two_owners_is_not_supported(db_session):
    from backend.app.core.permissions import Permission
    from backend.tests.integration.test_api_key_owner_authority import _user

    first = await _user(db_session, "c33-first", [Permission.CLOUD_AUTH.value])
    second = await _user(db_session, "c33-second", [Permission.CLOUD_AUTH.value])
    for owner in (first, second):
        db_session.add(
            UserFilamentPreset(
                owner_user_id=owner.id,
                ecosystem="bambu",
                source="cloud_bambu",
                cloud_id="PFUS3514two",
                name="Shared account PETG",
                family_filament_id="GFG00",
                filament_type="PETG",
            )
        )
    printer, spool, state, client = await _fixture(db_session, slicer_filament="PFUS3514two")
    assert await tag_preset.preset_owner(db_session, spool) == (False, None)
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is False
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_a_system_family_needs_no_owner(db_session):
    _printer, spool, _state, _client = await _fixture(db_session, filament_family_id="GFG99")
    assert await tag_preset.preset_owner(db_session, spool) == (True, None)


@pytest.mark.asyncio
async def test_the_backup_compatibility_projection_is_unchanged(db_session):
    """An RFID slot is never projected (m175): the spool's actual plan goes out, as a manual assign's (L4)."""
    printer, spool, state, client = await _fixture(
        db_session,
        policy={"normalize_color": True, "canonical_color_rgba": "000000FF", "generic_base_material": True},
        filament_family_id="GFG99",
    )
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is True
    payload = client.ams_set_filament_setting.call_args.kwargs
    assert (payload["tray_info_idx"], payload["tray_color"]) == ("GFG99", "00FF00FF")


@pytest.mark.asyncio
@pytest.mark.parametrize("manual_multi_color", [False, True])
async def test_a_multi_colour_spool_is_assembled_as_bambu_studio_does(db_session, manual_multi_color):
    """Without fun2 bit 23 the printer is sent tray_color alone; with it, the spool's stops (upstream #3767)."""
    printer, spool, state, client = await _fixture(
        db_session,
        manual_multi_color=manual_multi_color,
        filament_family_id="GFG99",
        extra_colors="FF0000FF,0000FFFF",
    )
    sent, _, _ = await _apply(db_session, printer, spool, state, client)
    assert sent is True
    published = json.loads(client._client.publish.call_args[0][1])["print"]
    assert published["tray_info_idx"] == "GFG99"
    assert ("cols" in published) is manual_multi_color


# ── Spoolman ─────────────────────────────────────────────────────────────────


def _spoolman_spool(stored_preset: str | None) -> dict:
    extra = {"bambu_slicer_filament": json.dumps(stored_preset)} if stored_preset else {}
    return {
        "id": 21,
        "remaining_weight": 800.0,
        "used_weight": 200.0,
        "registered": "2026-09-01T10:00:00Z",
        "archived": False,
        "filament": {
            "id": 5,
            "name": "PETG",
            "material": "PETG",
            "color_hex": "00FF00",
            "weight": 1000,
            "spool_weight": 250,
            "vendor": {"id": 1, "name": "Generic"},
        },
        "extra": extra,
    }


async def _apply_spoolman(db_session, spoolman_spool, *, new_load=True, model="P1S", **state_fields):
    state = SimpleNamespace(
        nozzles=[],
        ams_extruder_map={},
        support_user_preset=True,
        nozzle_volume_type="standard",
        raw_data={},
        **state_fields,
    )
    configure = AsyncMock(return_value=True)
    with (
        patch.object(printer_manager, "get_status", return_value=state),
        patch.object(printer_manager, "get_model", return_value=model),
        patch(
            "backend.app.api.routes.spoolman_inventory.resolve_spoolman_slot_kprofile",
            new=AsyncMock(return_value=None),
        ),
        patch("backend.app.api.routes.spoolman_inventory.apply_spoolman_spool_to_slot", new=configure),
        patch("backend.app.core.websocket.ws_manager.broadcast", new=AsyncMock()),
    ):
        sent = await tag_preset.apply_spoolman_spool_preset(
            db_session,
            printer_id=3,
            ams_id=0,
            tray_id=1,
            spoolman_spool=spoolman_spool,
            current_tray_info_idx="GFG00",
            new_load=new_load,
        )
    return sent, configure


@pytest.mark.asyncio
async def test_spoolman_a_stored_preset_of_another_filament_is_sent(db_session):
    sent, configure = await _apply_spoolman(db_session, _spoolman_spool("GFG99"))
    assert sent is True
    kw = configure.await_args.kwargs
    assert (kw["spoolman_spool_id"], kw["ams_id"], kw["tray_id"], kw["spool_registered"]) == (
        21,
        0,
        1,
        "2026-09-01T10:00:00Z",
    )


@pytest.mark.asyncio
async def test_spoolman_without_a_preset_of_its_own_sends_nothing(db_session):
    sent, configure = await _apply_spoolman(db_session, _spoolman_spool(None))
    assert sent is False
    configure.assert_not_awaited()


@pytest.mark.asyncio
async def test_spoolman_the_tags_own_filament_sends_nothing(db_session):
    sent, configure = await _apply_spoolman(db_session, _spoolman_spool("GFG00"))
    assert sent is False
    configure.assert_not_awaited()


@pytest.mark.asyncio
async def test_spoolman_a_restart_sends_nothing(db_session):
    sent, configure = await _apply_spoolman(db_session, _spoolman_spool("GFG99"), new_load=False)
    assert sent is False
    configure.assert_not_awaited()


@pytest.mark.asyncio
async def test_spoolman_never_into_the_slot_a_running_print_feeds_from(db_session):
    sent, configure = await _apply_spoolman(db_session, _spoolman_spool("GFG99"), state="RUNNING", tray_now=1)
    assert sent is False
    configure.assert_not_awaited()
    # The load waits for the print (R8-L2).
    sent, configure = await _apply_spoolman(db_session, _spoolman_spool("GFG99"), new_load=False, state="IDLE")
    assert sent is True
    configure.assert_awaited_once()


# ── the weight follows a tag read P2 decides on (G03 §W4 input 2, review r1 W-5) ──


@pytest.mark.asyncio
async def test_a_tag_read_marks_the_slots_weight_due_on_a_model_that_takes_it(db_session):
    """Re-read RFID with the tag's own filament: no preset goes out, the tray shows the tag's weight again."""
    from backend.app.services import slot_filament_weight

    printer, spool, state, client = await _fixture(db_session)
    client.model = "H3C"

    async def read(**kwargs):
        return await tag_preset.apply_internal_spool_preset(
            db_session, printer_id=printer.id, ams_id=0, tray_id=1, spool=spool, current_tray=TAG_TRAY, **kwargs
        )

    with (
        patch.object(printer_manager, "get_client", return_value=client),
        patch.object(printer_manager, "get_status", return_value=state),
        patch.object(printer_manager, "get_model", return_value="H3C"),
    ):
        assert await read(new_load=False) is False  # the first report after a restart decides nothing
        assert not slot_filament_weight.weight_pending(printer.id, 0, 1)

        assert await read(new_load=False, tag_read=True) is False

    assert slot_filament_weight.weight_pending(printer.id, 0, 1)
    client.ams_set_filament_setting.assert_not_called()


@pytest.mark.asyncio
async def test_a_spoolman_load_marks_the_slots_weight_due_too(db_session):
    from backend.app.services import slot_filament_weight

    with patch.object(printer_manager, "get_client", return_value=None):
        sent, _configure = await _apply_spoolman(db_session, _spoolman_spool(None), model="H3C")

    assert sent is False
    assert slot_filament_weight.weight_pending(3, 0, 1)


@pytest.mark.asyncio
async def test_a_tag_read_marks_nothing_on_a_model_that_takes_no_weight(db_session):
    """The mark is the sender's own gate (r2 N-2): an X1C tray marked once would stay out of every
    start snapshot, with nothing to ever send its weight and clear it."""
    from backend.app.services import slot_filament_weight

    printer, spool, state, client = await _fixture(db_session)
    client.model = "X1C"

    async def read(**kwargs):
        return await tag_preset.apply_internal_spool_preset(
            db_session, printer_id=printer.id, ams_id=0, tray_id=1, spool=spool, current_tray=TAG_TRAY, **kwargs
        )

    with (
        patch.object(printer_manager, "get_client", return_value=client),
        patch.object(printer_manager, "get_status", return_value=state),
        patch.object(printer_manager, "get_model", return_value="X1C"),
    ):
        await read(new_load=False)
        await read(new_load=False, tag_read=True)

    assert not slot_filament_weight.weight_pending(printer.id, 0, 1)


@pytest.mark.asyncio
async def test_a_spoolman_load_marks_nothing_on_a_model_that_takes_no_weight(db_session):
    from backend.app.services import slot_filament_weight

    with patch.object(printer_manager, "get_client", return_value=None):
        await _apply_spoolman(db_session, _spoolman_spool(None), model="P1S")

    assert not slot_filament_weight.weight_pending(3, 0, 1)
