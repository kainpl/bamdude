"""A slot's remaining weight on the H3C / P3C, from the inventory (G03 §W, upstream #3586).

One sender (``services/slot_filament_weight``): Studio's limits, once per fill and weight, held by a
print until its booking, the tag doors, Spoolman's outage, and the remain% sync that never reads our
own figure back from a tray without the assigned spool's tag.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services import slot_filament_weight as weights
from backend.app.services.slot_filament_weight import (
    FilamentWeight,
    filament_weight,
    inventory_weight,
    reads_as,
    remain_is_a_reading,
)

pytestmark = pytest.mark.integration

RFID_UUID = "A1B2C3D4E5F647189A3B4C5D6E7F8091"  # an RFC 4122 v4 id, as a Bambu tag


class TestTheWeight:
    @pytest.mark.parametrize(
        ("total", "remain", "expected"),
        [
            (1000, 965, FilamentWeight(1000, 965)),
            (1000, 1200, FilamentWeight(1000, 1000)),  # more than the total: a full spool
            (1000, 0.4, None),  # less than a gram left
            (1000, -5, None),
            (0, 0, None),
            (10001, 500, None),  # a total above Studio's limit
            (None, 500, None),
            (True, 500, None),  # a bool is no weight
        ],
    )
    def test_studios_limits(self, total, remain, expected):
        assert filament_weight(total, remain) == expected

    def test_a_bambu_spool_is_capped_at_1000_g(self):
        assert filament_weight(3000, 2500, rfid=True) == FilamentWeight(3000, 1000, True)
        assert filament_weight(3000, 2500) == FilamentWeight(3000, 2500)

    def test_the_inventory_spool(self):
        assert inventory_weight(1000, 35) == FilamentWeight(1000, 965)
        assert inventory_weight(None, 0) is None  # no label weight: nothing to send

    def test_the_printer_rounds_down(self):
        assert FilamentWeight(1000, 965).percent == 96
        assert reads_as(1000, 965, 96)
        assert not reads_as(1000, 965, 97)


# ── the sender ───────────────────────────────────────────────────────────────


class _Client:
    def __init__(self, model="H3C"):
        self.model = model
        self.state = SimpleNamespace(connected=True)
        self.sent: list[tuple[int, int, int, int]] = []
        self.awaiting: set[tuple[int, int]] = set()

    def ams_set_filament_weight(self, ams_id, tray_id, weight):
        self.sent.append((ams_id, tray_id, weight.total, weight.remain))
        return True

    def setting_awaits_answer(self, ams_id, tray_id):
        return (ams_id, tray_id) in self.awaiting


def _tray(tray_id, *, remain=-1, uuid="", present=True, ttype="PLA"):
    return {"id": tray_id, "tray_type": ttype, "remain": remain, "tray_uuid": uuid, "tag_uid": "", "exists": present}


class _Printer:
    def __init__(self, printer_id, trays, *, model="H3C", state="IDLE"):
        self.printer_id = printer_id
        self.client = _Client(model)
        self.status = SimpleNamespace(connected=True, state=state, raw_data={"ams": [{"id": 0, "tray": trays}]})

    def trays(self, *trays):
        self.status.raw_data["ams"][0]["tray"] = list(trays)

    def manager(self):
        return SimpleNamespace(
            get_client=lambda _pid: self.client,
            get_status=lambda _pid: self.status,
            printer_life=lambda _pid: 1,
            printer_life_is_current=lambda _pid, _life: True,
            get_model=lambda _pid: self.client.model,
        )


async def _assign(db, printer_id, tray_id, *, label=1000, used=35.0, tag_uid=None, tray_uuid=None):
    spool = Spool(
        material="PLA",
        subtype="Basic",
        brand="X",
        rgba="000000FF",
        label_weight=label,
        weight_used=used,
        tag_uid=tag_uid,
        tray_uuid=tray_uuid,
    )
    db.add(spool)
    await db.flush()
    db.add(SpoolAssignment(spool_id=spool.id, printer_id=printer_id, ams_id=0, tray_id=tray_id))
    await db.commit()
    return spool


async def _pass(printer, **kwargs):
    with patch("backend.app.services.printer_manager.printer_manager", printer.manager()):
        await weights.send_weights(printer.printer_id, **kwargs)


async def _booked(printer):
    with patch("backend.app.services.printer_manager.printer_manager", printer.manager()):
        await weights.print_booked(printer.printer_id)


class TestTheSender:
    async def test_a_tray_without_a_weight_gets_its_spools_once(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])

        await _pass(printer)
        await _pass(printer)  # the printer has not shown it yet (or refused): once per fill

        assert printer.client.sent == [(0, 0, 1000, 965)]

    async def test_a_model_that_does_not_take_it_gets_nothing(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)], model="X1C")

        await _pass(printer)

        assert printer.client.sent == []

    async def test_after_a_restart_only_a_tray_that_does_not_read_as_the_inventory(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)  # 965 g of 1000: 96 %
        await _assign(db_session, printer_row.id, 1, used=500)  # 500 g: 50 %
        printer = _Printer(printer_row.id, [_tray(0, remain=96), _tray(1, remain=70)])

        await _pass(printer)

        assert printer.client.sent == [(0, 1, 1000, 500)]

    async def test_a_slot_seen_empty_gets_the_weight_on_its_next_fill(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0, remain=96)])
        await _pass(printer)  # the first pass: 96 % reads as 965 g — nothing to send
        printer.trays(_tray(0, present=False, ttype=""))
        await _pass(printer)
        printer.trays(_tray(0, remain=100))  # refilled: the printer shows its own guess

        await _pass(printer)

        assert printer.client.sent == [(0, 0, 1000, 965)]

    async def test_held_by_the_print_until_it_is_booked_then_sent_once(self, db_session, printer_factory):
        """N9 / M5: what goes out is checked — once after the booking, not on the held pass."""
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)], state="RUNNING")

        await _pass(printer)
        assert printer.client.sent == []

        printer.status.state = "FINISH"
        await _booked(printer)
        await _booked(printer)  # the reconcile books it again: nothing new to send

        assert printer.client.sent == [(0, 0, 1000, 965)]

    async def test_the_booking_sends_the_new_remaining_weight(self, db_session, printer_factory):
        printer_row = await printer_factory()
        spool = await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])
        await _pass(printer)
        printer.trays(_tray(0, remain=96))
        spool.weight_used = 135.0  # the print booked 100 g
        await db_session.commit()

        await _booked(printer)

        assert printer.client.sent == [(0, 0, 1000, 965), (0, 0, 1000, 865)]

    async def test_a_tag_that_is_not_the_spools_gets_nothing(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0, tray_uuid="0" * 31 + "1")
        printer = _Printer(printer_row.id, [_tray(0, uuid=RFID_UUID)])

        await _pass(printer)

        assert printer.client.sent == []

    async def test_the_spools_own_tag_gets_the_rfid_cap(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0, label=3000, used=0, tray_uuid=RFID_UUID)
        printer = _Printer(printer_row.id, [_tray(0, uuid=RFID_UUID)])

        await _pass(printer)

        assert printer.client.sent == [(0, 0, 3000, 1000)]

    async def test_a_setting_the_weight_follows_is_waited_for(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])
        printer.client.awaiting.add((0, 0))

        await _pass(printer)
        assert printer.client.sent == []

        printer.client.awaiting.clear()
        with patch("backend.app.services.printer_manager.printer_manager", printer.manager()):
            await weights.setting_accepted(printer_row.id, 0, 0)
        assert printer.client.sent == [(0, 0, 1000, 965)]

    async def test_a_tag_door_sends_the_weight_without_a_setting(self, db_session, printer_factory):
        """N8: the tag auto-assign marks the slot; the pass after it sends the weight."""
        from backend.app.services.spool_tag_matcher import auto_assign_spool

        printer_row = await printer_factory()
        spool = Spool(material="PLA", brand="Bambu", rgba="000000FF", label_weight=1000, weight_used=0.0)
        db_session.add(spool)
        await db_session.commit()  # the test engine shares one connection: the pass must not roll it back
        printer = _Printer(printer_row.id, [_tray(0, remain=100)])
        await _pass(printer)  # 100 % reads as a full spool: nothing yet
        manager = MagicMock()
        manager.get_status.return_value = printer.status
        manager.get_client.return_value = None
        manager.ensure_fresh_connection = AsyncMock()
        with patch("backend.app.services.printer_manager.printer_manager", printer.manager()):
            await auto_assign_spool(printer_row.id, 0, 0, spool, manager, db_session, live_tray=_tray(0, remain=100))
        await db_session.commit()

        await _pass(printer)

        assert printer.client.sent == [(0, 0, 1000, 1000)]


class TestSpoolman:
    async def _spoolman_on(self, db):
        from backend.app.models.settings import Settings

        db.add(Settings(key="spoolman_enabled", value="true"))
        db.add(Settings(key="spoolman_url", value="http://spoolman.local:7912"))
        await db.commit()

    async def _bind(self, db, printer_id, number):
        from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment

        db.add(SpoolmanSlotAssignment(printer_id=printer_id, ams_id=0, tray_id=0, spoolman_spool_id=number))
        await db.commit()

    async def test_an_outage_waits_and_the_answer_sends(self, db_session, printer_factory):
        from backend.app.services.spoolman import SpoolmanUnavailableError

        printer_row = await printer_factory()
        await self._spoolman_on(db_session)
        await self._bind(db_session, printer_row.id, 7)
        printer = _Printer(printer_row.id, [_tray(0)])
        client = AsyncMock()
        client.get_spool = AsyncMock(side_effect=SpoolmanUnavailableError("down"))
        with patch("backend.app.services.spoolman.get_spoolman_client", AsyncMock(return_value=client)):
            await _pass(printer)
            assert printer.client.sent == [] and printer_row.id in weights._waiting_for_spoolman

            client.get_spool = AsyncMock(return_value={"id": 7, "initial_weight": 1000, "remaining_weight": 640})
            await _pass(printer)

        assert printer.client.sent == [(0, 0, 1000, 640)]
        assert printer_row.id not in weights._waiting_for_spoolman

    async def test_a_number_that_names_another_spool_writes_nothing(self, db_session, printer_factory):
        from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment

        printer_row = await printer_factory()
        await self._spoolman_on(db_session)
        db_session.add(
            SpoolmanSlotAssignment(
                printer_id=printer_row.id,
                ams_id=0,
                tray_id=0,
                spoolman_spool_id=7,
                spool_registered="2026-01-01T00:00:00Z",
            )
        )
        await db_session.commit()
        printer = _Printer(printer_row.id, [_tray(0)])
        client = AsyncMock()
        client.get_spool = AsyncMock(
            return_value={
                "id": 7,
                "registered": "2026-06-01T00:00:00Z",
                "initial_weight": 1000,
                "remaining_weight": 640,
            }
        )
        with patch("backend.app.services.spoolman.get_spoolman_client", AsyncMock(return_value=client)):
            await _pass(printer)

        assert printer.client.sent == []


class TestTheSyncNeverReadsOurFigureBack:
    def test_an_untagged_tray_on_a_model_that_takes_our_weight(self):
        """W7 (b): no tag of the assigned spool — the tray shows what we sent; never read back."""
        args = {"spool_tags": set(), "total": 1000, "remaining": 965}
        assert not remain_is_a_reading("H3C", (1, 0, 0), ("inventory", 5), _tray(0, remain=80), **args)
        assert remain_is_a_reading("X1C", (1, 0, 0), ("inventory", 5), _tray(0, remain=80), **args)

    def test_a_tagged_tray_reads_unless_the_inventory_already_reads_as_it(self):
        tray = _tray(0, remain=96, uuid=RFID_UUID)
        tags = {RFID_UUID}
        assert not remain_is_a_reading(
            "H3C", (1, 0, 0), ("inventory", 5), tray, spool_tags=tags, total=1000, remaining=965
        )
        assert remain_is_a_reading("H3C", (1, 0, 0), ("inventory", 5), tray, spool_tags=tags, total=1000, remaining=990)

    def test_not_while_the_weight_sent_has_not_shown(self):
        weights._note((1, 0, 0), ("inventory", 5), FilamentWeight(1000, 500, True), sent=True)
        tray = _tray(0, remain=96, uuid=RFID_UUID)
        assert not remain_is_a_reading(
            "H3C", (1, 0, 0), ("inventory", 5), tray, spool_tags={RFID_UUID}, total=1000, remaining=500
        )

    async def test_the_live_sync_leaves_an_untagged_h3c_spool_alone(self, db_session, printer_factory):
        from backend.app.main import _remain_is_a_reading

        printer_row = await printer_factory()
        spool = await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0, remain=50)])
        with patch("backend.app.main.printer_manager", printer.manager()):
            assert not _remain_is_a_reading(printer_row.id, 0, 0, spool, _tray(0, remain=50))
        printer.client.model = "X1C"
        with patch("backend.app.main.printer_manager", printer.manager()):
            assert _remain_is_a_reading(printer_row.id, 0, 0, spool, _tray(0, remain=50))


class TestTheStartSnapshot:
    def test_a_tray_whose_weight_is_due_has_no_start_figure(self):
        with patch("backend.app.services.printer_manager.printer_manager", _Printer(1, []).manager()):
            weights.mark_pending((1, 0, 0))
        assert weights.weight_pending(1, 0, 0)
        assert not weights.weight_pending(1, 0, 1)

    async def test_a_printer_that_takes_no_weight_keeps_every_start_figure(self, db_session, printer_factory):
        """A tag door marks only a printer whose model takes a weight: on an X1C nothing would ever
        send the weight and clear the mark, and the tray would stay out of every start snapshot."""
        from backend.app.services.spool_tag_matcher import auto_assign_spool

        printer_row = await printer_factory()
        spool = Spool(material="PLA", brand="Bambu", rgba="000000FF", label_weight=1000, weight_used=0.0)
        db_session.add(spool)
        await db_session.commit()
        printer = _Printer(printer_row.id, [_tray(0, remain=80)], model="X1C")
        manager = MagicMock()
        manager.get_status.return_value = printer.status
        manager.get_client.return_value = None
        manager.ensure_fresh_connection = AsyncMock()
        with patch("backend.app.services.printer_manager.printer_manager", printer.manager()):
            await auto_assign_spool(printer_row.id, 0, 0, spool, manager, db_session, live_tray=_tray(0, remain=80))
            weights.mark_pending((printer_row.id, 0, 1))
        await db_session.commit()

        assert not weights.weight_pending(printer_row.id, 0, 0)
        assert not weights.weight_pending(printer_row.id, 0, 1)


# ── the MQTT side: the weight follows the accepted setting ──────────────────


def _mqtt(model="H3C"):
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    accepted: list[tuple[int, int]] = []
    client = BambuMQTTClient(
        "127.0.0.1", "SERIAL", "code", model=model, on_setting_accepted=lambda a, t: accepted.append((a, t))
    )
    client._client = MagicMock()
    client.state.connected = True
    client.state.raw_data = {"ams": [{"id": 0, "tray": [{"id": 0, "tray_info_idx": "GFA00"}]}]}
    return client, accepted


def _published(client):
    return [json.loads(call.args[1])["print"] for call in client._client.publish.call_args_list]


def _setting(client, idx="GFL99", follows=True):
    return client.ams_set_filament_setting(
        ams_id=0,
        tray_id=0,
        tray_info_idx=idx,
        tray_type="PLA",
        tray_sub_brands="",
        tray_color="000000FF",
        nozzle_temp_min=190,
        nozzle_temp_max=230,
        weight_follows=follows,
    )


class TestTheSettingAnswer:
    def test_an_explicit_success_calls_the_sender(self):
        client, accepted = _mqtt()
        _setting(client)
        seq = _published(client)[-1]["sequence_id"]
        assert seq != "0" and client.setting_awaits_answer(0, 0)

        client._weight_after_setting({"command": "ams_filament_setting", "sequence_id": seq, "result": "success"})

        assert accepted == [(0, 0)] and not client.setting_awaits_answer(0, 0)

    @pytest.mark.parametrize("answer", [{"result": "fail"}, {}])
    def test_a_refusal_or_no_result_drops_it(self, answer):
        client, accepted = _mqtt()
        _setting(client)
        seq = _published(client)[-1]["sequence_id"]

        client._weight_after_setting({"sequence_id": seq, **answer})

        assert accepted == []

    def test_a_late_answer_drops_it(self):
        client, accepted = _mqtt()
        client._weight_after_setting_timeout = -1.0
        _setting(client)
        seq = _published(client)[-1]["sequence_id"]

        client._weight_after_setting({"sequence_id": seq, "result": "success"})

        assert accepted == []

    def test_a_slot_that_held_the_preset_gets_it_at_once(self):
        client, accepted = _mqtt()
        _setting(client, idx="GFA00")
        assert _published(client)[-1]["sequence_id"] == "0" and accepted == [(0, 0)]

    def test_a_model_that_does_not_take_it_keeps_sequence_0(self):
        client, accepted = _mqtt(model="X1C")
        _setting(client)
        assert _published(client)[-1]["sequence_id"] == "0" and accepted == []

    def test_the_weight_command_in_studios_form(self):
        client, _accepted = _mqtt()
        assert client.ams_set_filament_weight(0, 2, FilamentWeight(1000, 640))
        command = _published(client)[-1]
        assert command["command"] == "set_filament_weight"
        assert (command["total"], command["remain"], command["src_id"]) == (1000, 640, 1)

    def test_never_to_an_external_input(self):
        client, _accepted = _mqtt()
        assert not client.ams_set_filament_weight(255, 0, FilamentWeight(1000, 640))
