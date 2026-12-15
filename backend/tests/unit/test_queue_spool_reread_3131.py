"""«Read new AMS spools before a job» -- which slots, whether the AMS can read them, and the read itself.

Upstream #3131, G02 C25. Only the firmware's three masks say a slot holds a spool the AMS has not read; the
read is the slot's Re-read RFID with its refusals, bounded per slot and overall, and it stops on a refusal, a
disconnect or a print.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services import ams_rfid_reread as reads
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.utils.tray_ids import AmsType, TrayLayout


def _units(*unit_ids: int, slots: int = 4) -> list[dict]:
    return [{"id": str(uid), "tray": [{"id": str(s)} for s in range(1 if uid >= 128 else slots)]} for uid in unit_ids]


class FakeClient:
    """A printer whose AMS reads a slot when asked, after ``read_after`` polls (``None``: never)."""

    def __init__(
        self,
        units,
        *,
        exist,
        done,
        reading=0,
        tray_now=255,
        layout=None,
        read_after: int | None = 1,
        refuse: dict | None = None,
        verdict_refuse: dict | None = None,
    ):
        self.state = SimpleNamespace(
            raw_data={"ams": units},
            tray_exist_bits=exist,
            tray_read_done_bits=done,
            tray_reading_bits=reading,
            tray_now=tray_now,
            connected=True,
            state="IDLE",
        )
        self._layout = layout if layout is not None else TrayLayout()
        self.read_after = read_after
        self.refuse = refuse or {}
        self.verdict_refuse = verdict_refuse or {}
        self.asked: list[tuple[int, int]] = []
        self._pending: dict[int, int] = {}

    def tray_layout(self):
        return self._layout

    def _bit(self, ams_id, slot):
        return reads._bit(self, ams_id, slot)

    def ams_refresh_tray(self, ams_id, slot):
        self.asked.append((ams_id, slot))
        if (ams_id, slot) in self.refuse:
            return False, self.refuse[(ams_id, slot)]
        bit = self._bit(ams_id, slot)
        self.state.tray_reading_bits |= 1 << bit
        if self.read_after is not None:
            self._pending[bit] = self.read_after
        return True, "sent"

    async def await_rfid_refresh(self, ams_id, slot):
        if (ams_id, slot) in self.verdict_refuse:
            return False, self.verdict_refuse[(ams_id, slot)]
        return True, "accepted"

    def tick(self):
        """One poll of time: a slot being read finishes when its count runs out."""
        for bit in list(self._pending):
            self._pending[bit] -= 1
            if self._pending[bit] <= 0:
                del self._pending[bit]
                self.state.tray_reading_bits &= ~(1 << bit)
                self.state.tray_read_done_bits |= 1 << bit


class Clock:
    def __init__(self, client: FakeClient | None = None):
        self.now = 0.0
        self.client = client

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.client is not None:
            self.client.tick()


class TestUnreadSlots:
    def test_a_present_slot_neither_read_nor_reading_is_unread(self):
        # Slot 0 read, 1 read (no tag: read-done is enough), 2 being read, 3 not read, AMS 1 slot 0 empty.
        client = FakeClient(_units(0, 1), exist=0b1111, done=0b0011, reading=0b0100)

        assert reads.unread_slots(client) == [(0, 3)]

    def test_an_ams_ht_slot_sits_at_bit_sixteen(self):
        client = FakeClient(_units(0, 128), exist=(1 << 16) | 0b1, done=0b1)

        assert reads.unread_slots(client) == [(128, 0)]

    def test_without_the_masks_nothing_is_unread(self):
        assert reads.unread_slots(FakeClient(_units(0), exist=None, done=None)) == []
        assert reads.unread_slots(FakeClient(_units(0), exist=0b1, done=None)) == []

    def test_a_printer_without_an_ams_has_nothing_to_read(self):
        client = FakeClient([], exist=0b1, done=0)
        client.state.raw_data = {}

        assert reads.unread_slots(client) == []


class TestReadableNow:
    def test_an_unloaded_ams_can_read_every_slot(self):
        client = FakeClient(_units(0), exist=0b11, done=0)

        assert reads.readable_now(client, [(0, 0), (0, 1)]) == [(0, 0), (0, 1)]

    def test_with_filament_loaded_nothing_is_tried(self):
        client = FakeClient(_units(0), exist=0b11, done=0, tray_now=2)

        assert reads.readable_now(client, [(0, 0), (0, 1)]) == []

    def test_a_direct_rack_reads_only_the_trays_its_one_reader_allows(self, monkeypatch):
        from backend.app.services import direct_rack_actions

        layout = TrayLayout(units=((0, AmsType.AMS),), direct_rack=True, rack_size=6)
        client = FakeClient(_units(0), exist=0b111, done=0, tray_now=1, layout=layout)
        monkeypatch.setattr(
            direct_rack_actions,
            "actions_of",
            lambda _client: {
                0: SimpleNamespace(read_refusal=None),
                1: SimpleNamespace(read_refusal="tray_busy"),
            },
        )

        # Slot 0 allowed (tray_now does not count on a rack), 1 refused, 2 not named by the reader.
        assert reads.readable_now(client, [(0, 0), (0, 1), (0, 2)]) == [(0, 0)]


@pytest.mark.asyncio
class TestRereadSlots:
    async def test_each_slot_is_asked_in_turn_and_read(self):
        client = FakeClient(_units(0), exist=0b11, done=0)
        clock = Clock(client)
        read: list[tuple[int, int]] = []

        result = await reads.reread_slots(
            client,
            [(0, 0), (0, 1)],
            is_printing=lambda: False,
            on_read=lambda a, s: read.append((a, s)),
            sleep=clock.sleep,
            clock=clock,
        )

        assert client.asked == [(0, 0), (0, 1)]
        assert (result.read, result.timed_out, result.sent, result.refused) == (2, 0, [(0, 0), (0, 1)], None)
        assert read == [(0, 0), (0, 1)]

    async def test_a_slot_that_never_reads_times_out_and_the_next_is_still_asked(self):
        client = FakeClient(_units(0), exist=0b11, done=0, read_after=None)
        clock = Clock(client)

        result = await reads.reread_slots(
            client, [(0, 0), (0, 1)], is_printing=lambda: False, sleep=clock.sleep, clock=clock, slot_timeout=5
        )

        assert client.asked == [(0, 0), (0, 1)]
        assert (result.read, result.timed_out) == (0, 2)

    async def test_a_refusal_stops_the_read(self):
        client = FakeClient(_units(0), exist=0b111, done=0, refuse={(0, 1): "filament loaded"})
        clock = Clock(client)

        result = await reads.reread_slots(
            client, [(0, 0), (0, 1), (0, 2)], is_printing=lambda: False, sleep=clock.sleep, clock=clock
        )

        assert client.asked == [(0, 0), (0, 1)]
        assert result.refused == "filament loaded"
        assert result.sent == [(0, 0)]

    async def test_the_printers_own_refusal_stops_it_too(self):
        client = FakeClient(_units(0), exist=0b11, done=0, verdict_refuse={(0, 0): "rejected"})
        clock = Clock(client)

        result = await reads.reread_slots(
            client, [(0, 0), (0, 1)], is_printing=lambda: False, sleep=clock.sleep, clock=clock
        )

        assert client.asked == [(0, 0)]
        assert (result.refused, result.sent) == ("rejected", [])

    async def test_a_print_starting_stops_it(self):
        client = FakeClient(_units(0), exist=0b11, done=0)
        clock = Clock(client)
        printing = iter([False, True])

        result = await reads.reread_slots(
            client, [(0, 0), (0, 1)], is_printing=lambda: next(printing, True), sleep=clock.sleep, clock=clock
        )

        assert client.asked == [(0, 0)]
        assert result.stopped == "printer started printing"

    async def test_a_disconnect_stops_it(self):
        client = FakeClient(_units(0), exist=0b11, done=0)
        client.state.connected = False

        result = await reads.reread_slots(client, [(0, 0)], is_printing=lambda: False, sleep=Clock().sleep)

        assert client.asked == []
        assert result.stopped == "printer disconnected"

    async def test_the_overall_bound_ends_it(self):
        client = FakeClient(_units(0), exist=0b1111, done=0, read_after=None)
        clock = Clock(client)

        result = await reads.reread_slots(
            client,
            [(0, 0), (0, 1), (0, 2), (0, 3)],
            is_printing=lambda: False,
            sleep=clock.sleep,
            clock=clock,
            slot_timeout=10,
            overall_timeout=15,
        )

        assert client.asked == [(0, 0), (0, 1)]
        assert result.stopped == "out of time"

    async def test_a_spool_pulled_while_reading_ends_the_wait_and_is_not_read(self):
        client = FakeClient(_units(0), exist=0b1, done=0, read_after=None)
        clock = Clock(client)
        read: list[tuple[int, int]] = []

        async def pull(seconds):
            await clock.sleep(seconds)
            client.state.tray_exist_bits = 0

        result = await reads.reread_slots(
            client,
            [(0, 0)],
            is_printing=lambda: False,
            on_read=lambda a, s: read.append((a, s)),
            sleep=pull,
            clock=clock,
        )

        assert (result.read, result.timed_out, result.emptied) == (0, 0, 1)
        assert read == []
        assert clock.now < 1

    async def test_at_most_max_slots_are_read(self):
        client = FakeClient(_units(0, 1, 2), exist=(1 << 12) - 1, done=0)
        clock = Clock(client)
        slots = [(u, s) for u in range(3) for s in range(4)]

        result = await reads.reread_slots(client, slots, is_printing=lambda: False, sleep=clock.sleep, clock=clock)

        assert len(client.asked) == reads.MAX_SLOTS
        assert result.read == reads.MAX_SLOTS


class TestTheMasksComeFromTheStatus:
    def _client(self):
        return BambuMQTTClient(ip_address="192.168.1.100", serial_number="TEST123", access_code="12345678")

    def test_a_status_frame_sets_the_three_masks(self):
        client = self._client()

        client._handle_ams_data(
            {
                "ams": [{"id": "0", "tray": [{"id": "0"}, {"id": "1"}]}],
                "tray_exist_bits": "3",
                "tray_read_done_bits": "1",
                "tray_reading_bits": "0",
            }
        )

        state = client.state
        assert (state.tray_exist_bits, state.tray_read_done_bits, state.tray_reading_bits) == (3, 1, 0)

    def test_an_acknowledgement_leaves_them_alone(self):
        client = self._client()
        client._handle_ams_data({"ams": [{"id": "0", "tray": [{"id": "0"}]}], "tray_exist_bits": "1"})

        client._handle_ams_data(
            {"ams": [{"id": "0", "tray": [{"id": "0"}]}], "tray_exist_bits": "0", "tray_read_done_bits": "1"},
            presence_is_status=False,
        )

        assert (client.state.tray_exist_bits, client.state.tray_read_done_bits) == (1, None)

    def test_a_frame_without_a_mask_keeps_the_last_one(self):
        client = self._client()
        client._handle_ams_data({"ams": [{"id": "0", "tray": [{"id": "0"}]}], "tray_read_done_bits": "1"})

        client._handle_ams_data({"ams": [{"id": "0", "tray": [{"id": "0"}]}]})

        assert client.state.tray_read_done_bits == 1
