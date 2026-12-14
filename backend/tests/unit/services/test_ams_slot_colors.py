"""A configured slot's colours, as Bambu Studio sends them (upstream #3767).

A printer with manual multi-colour editing (``fun2`` bit 23, the H3C among
them) takes a configured slot's colour from ``cols`` / ``ctype`` and kept its
old one: BamDude sent them only for a multi-colour spool, and to every printer,
with ``[rgba] + stops`` where the spool's colours are its stops alone. Studio
sends them only to such a printer, and always there: one colour as
``[tray_color]`` with ``ctype`` 2, several as the picked colours with 0
(gradient) or 1 (multi-colour).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.slot_assignment import SlotAssignmentPlan
from backend.app.services.slot_assignment_publish import publish_projected_slot
from backend.app.utils.ams_slot_colors import (
    CTYPE_GRADIENT,
    CTYPE_MULTI,
    CTYPE_SINGLE,
    spool_stops,
    tag_tray_colors,
)


def _client(manual_multi_color: bool) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="10.0.0.1", serial_number="H3C3767", access_code="c", model="P1S")
    client._client = MagicMock()
    client.state.connected = True
    client.state.manual_multi_color = manual_multi_color
    return client


def _sent(client: BambuMQTTClient, **kw) -> dict:
    args = {
        "ams_id": 0,
        "tray_id": 1,
        "tray_info_idx": "GFA00",
        "tray_type": "PLA",
        "tray_sub_brands": "",
        "tray_color": "ff0000ff",
        "nozzle_temp_min": 190,
        "nozzle_temp_max": 230,
    }
    args.update(kw)
    assert client.ams_set_filament_setting(**args)
    return json.loads(client._client.publish.call_args[0][1])["print"]


class TestTheWire:
    def test_one_colour_goes_as_itself_with_ctype_2(self):
        sent = _sent(_client(True))
        assert (sent["cols"], sent["ctype"]) == (["FF0000FF"], CTYPE_SINGLE)

    def test_several_colours_go_with_their_kind(self):
        sent = _sent(_client(True), cols=["00ff00ff", "0000ffff"], ctype=CTYPE_MULTI)
        assert (sent["cols"], sent["ctype"]) == (["00FF00FF", "0000FFFF"], CTYPE_MULTI)

    @pytest.mark.parametrize("cols", [[], ["00ff00ff", "0000ffff"]])
    def test_a_printer_without_the_bit_gets_neither_field(self, cols):
        sent = _sent(_client(False), cols=cols, ctype=CTYPE_GRADIENT)
        assert "cols" not in sent and "ctype" not in sent
        assert sent["tray_color"] == "FF0000FF"


class TestTheBit:
    @pytest.mark.parametrize(("fun2", "expected"), [("800000", True), ("7FFFFF", False), (1 << 23, True), ("0", False)])
    def test_fun2_bit_23_is_read(self, fun2, expected):
        client = BambuMQTTClient(ip_address="10.0.0.1", serial_number="H3C3767", access_code="c", model="H3C")
        client._process_message({"print": {"command": "push_status", "fun2": fun2}})
        assert client.state.manual_multi_color is expected


class TestTheSpoolsColours:
    def test_one_colour_has_no_stops(self):
        assert spool_stops(None) == ([], CTYPE_SINGLE)
        assert spool_stops("00FF00") == ([], CTYPE_SINGLE)

    def test_stops_are_a_gradient_unless_named_otherwise(self):
        assert spool_stops("00ff00,0000FFFF") == (["00FF00FF", "0000FFFF"], CTYPE_GRADIENT)

    @pytest.mark.parametrize(
        "kind",
        [{"subtype": "Multicolor"}, {"effect_type": "dual-color"}, {"effect_type": "tri-color"}],
    )
    def test_a_multi_colour_filament_is_multi(self, kind):
        assert spool_stops("00FF00FF,0000FFFF", **kind)[1] == CTYPE_MULTI

    def test_spoolmans_direction_decides(self):
        assert spool_stops("00FF00FF,0000FFFF", multi_color_direction="coaxial")[1] == CTYPE_MULTI
        assert (
            spool_stops("00FF00FF,0000FFFF", subtype="Multicolor", multi_color_direction="longitudinal")[1]
            == CTYPE_GRADIENT
        )


class TestTheTagsColours:
    TRAY = {"tray_uuid": "A" * 32, "tag_uid": "B" * 16, "cols": ["00FF00FF", "0000FFFF"], "ctype": 1}

    def test_the_spools_own_tag_keeps_its_colours(self):
        assert tag_tray_colors(self.TRAY, "a" * 32, None) == (["00FF00FF", "0000FFFF"], CTYPE_MULTI)
        assert tag_tray_colors(self.TRAY, None, "b" * 16) == (["00FF00FF", "0000FFFF"], CTYPE_MULTI)

    def test_another_tag_or_none_is_not_the_spools(self):
        assert tag_tray_colors(self.TRAY, "C" * 32, "D" * 16) is None
        assert tag_tray_colors({**self.TRAY, "tray_uuid": "0" * 32, "tag_uid": "0" * 16}, "0" * 32, "0" * 16) is None
        assert tag_tray_colors(None, "A" * 32, None) is None

    def test_one_reported_colour_is_single(self):
        assert tag_tray_colors({**self.TRAY, "cols": ["00FF00FF"]}, "A" * 32, None) == (["00FF00FF"], CTYPE_SINGLE)


def _plan(**kw) -> SlotAssignmentPlan:
    base = {
        "tray_info_idx": "GFA00",
        "setting_id": "GFSA00",
        "tray_type": "PLA",
        "tray_color": "00FF00FF",
        "cols": [],
        "ctype": 0,
        "nozzle_temp_min": 190,
        "nozzle_temp_max": 230,
    }
    base.update(kw)
    return SlotAssignmentPlan(**base)


async def _publish(db, *, policies=None, live_tray=None) -> dict:
    client = MagicMock()
    client.ams_set_filament_setting.return_value = True
    await publish_projected_slot(
        db,
        client,
        printer=SimpleNamespace(ams_policies=policies or {}),
        printer_id=1,
        ams_id=0,
        tray_id=1,
        actual_plan=_plan(),
        live_tray=live_tray,
        spool_tag_uid=None,
        spool_tray_uuid="A" * 32,
        material="PLA",
        extra_colors=None,
        printer_model="H3C",
        nozzle_diameter="0.4",
        supports_user_preset=False,
        source="test",
        verify=False,
    )
    return client.ams_set_filament_setting.call_args.kwargs


class TestTheProjectedPublish:
    @pytest.mark.asyncio
    async def test_a_slot_holding_the_spools_tag_keeps_the_tags_colours(self, db_session):
        sent = await _publish(db_session, live_tray=TestTheTagsColours.TRAY)
        assert (sent["cols"], sent["ctype"]) == (["00FF00FF", "0000FFFF"], CTYPE_MULTI)

    @pytest.mark.asyncio
    async def test_another_slot_gets_the_plans_colours(self, db_session):
        sent = await _publish(db_session, live_tray={**TestTheTagsColours.TRAY, "tray_uuid": "C" * 32})
        assert (sent["cols"], sent["ctype"]) == ([], 0)

    @pytest.mark.asyncio
    async def test_colour_mode_leaves_the_tag_slot_to_the_tag(self, db_session):
        """An RFID slot is never projected, so colour mode does not mask it and the tag's colours go out."""
        policies = {"backup_compatibility": {"normalize_color": True, "canonical_color_rgba": "000000FF"}}
        sent = await _publish(db_session, policies=policies, live_tray=TestTheTagsColours.TRAY)
        assert (sent["tray_color"], sent["cols"]) == ("00FF00FF", ["00FF00FF", "0000FFFF"])
