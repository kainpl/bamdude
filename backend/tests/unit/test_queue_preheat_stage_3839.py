"""A queue job's preheat on the printer's status, Start now, and the note of a wait that ran out
(upstream #3839, G02 N10).

The stage publishes itself to ``printer_manager`` while it heats and soaks (the card, the queue row and the
Cam Wall read it from the printer's status), clears itself however it ends, lets Start now end the wait or
the soak, and returns the note the print's archive keeps when the wait ran out short of its targets.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.api.routes.archives import _parse_preheat_note
from backend.app.api.routes.camwall import _kiosk_preheat
from backend.app.services import live_projection, preheat
from backend.app.services.printer_manager import PrinterManager

ITEM, OWNER = 42, 5


@pytest.fixture(autouse=True)
def _no_stage_left():
    yield
    preheat._heating.clear()
    preheat._start_now.clear()


def _client():
    client = MagicMock()
    for name in ("set_bed_temperature", "set_chamber_temperature", "set_airduct_mode"):
        setattr(client, name, MagicMock(return_value=True))
    return client


async def _stage(
    *,
    bed=60.0,
    chamber=50.0,
    max_wait=60,
    soak=30,
    model="X2D",
    item=ITEM,
    on_sleep=None,
    cancel_check=None,
    shown=None,
    sleeps=None,
    publish_fails=False,
):
    """Run the stage for a 60 °C bed and a 50 °C chamber; ``shown`` collects what it put on the status."""
    shown = [] if shown is None else shown
    sleeps = [] if sleeps is None else sleeps
    db = MagicMock()
    db.commit = AsyncMock()

    async def publish(_printer_id, info):
        if publish_fails:
            raise RuntimeError("no WebSocket")
        shown.append(None if info is None else dict(info))

    async def sleep(seconds):
        sleeps.append(seconds)
        if on_sleep is not None:
            on_sleep(len(sleeps))

    clock = iter(range(0, 100000, 3))  # the wait loop sees time advance 3 s per poll
    loop = MagicMock()
    loop.time = lambda: next(clock)
    ints = {"preheat_max_wait_seconds": max_wait, "preheat_soak_seconds": soak}
    state = SimpleNamespace(temperatures={"bed": bed, "chamber": chamber}, airduct_mode=0, raw_data={"ams": []})
    with (
        patch.object(preheat, "_get_bool_setting", AsyncMock(return_value=True)),
        patch.object(preheat, "_get_int_setting", AsyncMock(side_effect=lambda _d, k, default: ints.get(k, default))),
        patch.object(preheat.printer_manager, "get_client", return_value=_client()),
        patch.object(preheat.printer_manager, "get_status", return_value=state),
        patch.object(preheat.printer_manager, "publish_queue_preheat", publish),
        patch.object(preheat.chamber_history, "soak_remaining", lambda _p, _t, seconds: seconds),
        patch.object(preheat.asyncio, "sleep", sleep),
        patch.object(preheat.asyncio, "get_event_loop", return_value=loop),
    ):
        note = await preheat.preheat_and_soak(
            db,
            SimpleNamespace(id=7, model=model),
            SimpleNamespace(bed_temperature=60),
            options={"preheat_override": "on", "preheat_chamber_target_override": 50},
            cancel_check=cancel_check,
            queue_item_id=item,
            owner_id=OWNER,
        )
    return note, shown, sleeps


def _stages(shown):
    return [info and info["stage"] for info in shown]


class TestTheStageOnTheStatus:
    async def test_is_shown_heating_then_soaking_and_cleared_at_its_end(self):
        note, shown, sleeps = await _stage()

        assert note is None
        assert _stages(shown) == ["preheat", "soak", None]
        heating, soaking = shown[0], shown[1]
        assert heating["queue_item_id"] == ITEM and heating["created_by_id"] == OWNER
        assert (heating["bed_target"], heating["chamber_target"], heating["chamber_measured"]) == (60, 50, True)
        assert heating["started_at"] and heating["wait_ends_at"] and heating["soak_ends_at"] is None
        assert heating["timed_out"] is False
        assert soaking["soak_seconds"] == 30 and soaking["soak_ends_at"]
        assert sum(sleeps) == 30
        assert not preheat._heating

    async def test_names_no_job(self):
        """The card and the Cam Wall show no job name (owner, 2026-12-14); the queue row names it by its id."""
        _note, shown, _sleeps = await _stage()

        assert not {"name", "filename", "print_name", "subtask_name"} & set(shown[0])

    async def test_a_wait_that_runs_out_is_shown_and_kept_as_the_note(self):
        note, shown, _sleeps = await _stage(chamber=40.0, max_wait=9)

        assert note == {
            "kind": "max_wait",
            "waited_seconds": 9,
            "bed": 60.0,
            "bed_target": 60,
            "chamber": 40.0,
            "chamber_target": 50,
        }
        soaking = shown[1]
        assert soaking["stage"] == "soak" and soaking["timed_out"] is True
        assert (soaking["bed_reached"], soaking["chamber_reached"]) == (60.0, 40.0)

    async def test_a_chamber_nobody_measured_is_no_reading_in_the_note(self):
        """A P1S has no chamber sensor: only the bed can fall short, and the note says nothing of the chamber."""
        note, _shown, _sleeps = await _stage(bed=40.0, max_wait=9, model="P1S")

        assert note["bed"] == 40.0 and note["chamber"] is None

    async def test_a_cancel_still_clears_it(self):
        class Cancelled(Exception):
            pass

        calls = []

        def cancel_check():
            calls.append(1)
            if len(calls) > 1:
                raise Cancelled()

        shown = []
        with pytest.raises(Cancelled):
            await _stage(chamber=20.0, max_wait=600, cancel_check=cancel_check, shown=shown)

        assert _stages(shown) == ["preheat", None]
        assert not preheat._heating and not preheat._start_now

    async def test_a_status_that_cannot_be_pushed_never_stops_the_stage(self):
        note, _shown, sleeps = await _stage(publish_fails=True)

        assert note is None and sum(sleeps) == 30


class TestStartNow:
    async def test_ends_the_wait_and_skips_the_soak(self):
        note, shown, sleeps = await _stage(
            chamber=20.0, max_wait=600, on_sleep=lambda n: n == 1 and preheat.request_start_now(ITEM)
        )

        assert note is None
        assert _stages(shown) == ["preheat", None]
        assert len(sleeps) == 1

    async def test_ends_the_soak(self):
        _note, shown, sleeps = await _stage(on_sleep=lambda n: n == 1 and preheat.request_start_now(ITEM))

        assert _stages(shown) == ["preheat", "soak", None]
        assert len(sleeps) == 1

    async def test_for_another_job_changes_nothing(self):
        answers = []
        _note, _shown, sleeps = await _stage(
            on_sleep=lambda n: n == 1 and answers.append(preheat.request_start_now(ITEM + 1))
        )

        assert answers == [False]
        assert sum(sleeps) == 30

    async def test_after_the_stage_is_refused(self):
        await _stage()

        assert preheat.request_start_now(ITEM) is False
        assert not preheat._start_now

    def test_with_nothing_heating_is_refused(self):
        assert preheat.request_start_now(ITEM) is False


class TestThePrinterStatus:
    async def test_each_change_is_pushed_once(self):
        manager = PrinterManager()
        manager._broadcast_status_change = AsyncMock()

        await manager.publish_queue_preheat(7, {"stage": "preheat"})
        await manager.publish_queue_preheat(7, {"stage": "preheat"})
        await manager.publish_queue_preheat(7, {"stage": "soak"})
        assert manager.get_queue_preheat(7) == {"stage": "soak"}
        await manager.publish_queue_preheat(7, None)
        await manager.publish_queue_preheat(7, None)

        assert manager._broadcast_status_change.await_count == 3
        assert manager.get_queue_preheat(7) is None

    def test_the_push_carries_it_and_none_outside_the_stage(self):
        from backend.app.services.bambu_mqtt import PrinterState
        from backend.app.services.printer_manager import printer_manager, printer_state_to_dict

        info = {"stage": "soak", "soak_seconds": 30}
        with patch.object(printer_manager, "get_queue_preheat", side_effect=lambda pid: info if pid == 7 else None):
            assert printer_state_to_dict(PrinterState(), 7)["queue_preheat"] == info
            assert printer_state_to_dict(PrinterState(), 8)["queue_preheat"] is None

    def test_the_push_reaches_a_reader_of_the_printer(self):
        from backend.app.services.live_authority import Entitlements

        info = {"stage": "preheat", "bed_target": 60}
        prepared = live_projection.PreparedEvent(
            {"type": "printer_status", "printer_id": 7, "data": {"connected": True, "queue_preheat": info}}
        )
        reader = Entitlements(frozenset({"printers:read"}), None, 1, "account")

        assert live_projection.shape(prepared, reader)["data"]["queue_preheat"] == info

    def test_the_kiosk_wall_gets_the_stage_and_its_soak_only(self):
        info = {
            "queue_item_id": ITEM,
            "created_by_id": OWNER,
            "stage": "soak",
            "bed_target": 60,
            "soak_seconds": 30,
            "soak_ends_at": "2026-12-14T09:00:30+00:00",
        }

        assert _kiosk_preheat(info) == {
            "stage": "soak",
            "soak_seconds": 30,
            "soak_ends_at": "2026-12-14T09:00:30+00:00",
        }
        assert _kiosk_preheat(None) is None


@pytest.mark.parametrize(
    ("raw", "parsed"),
    [
        (None, None),
        ("", None),
        ('{"kind": "max_wait", "waited_seconds": 900}', {"kind": "max_wait", "waited_seconds": 900}),
        ("true", None),
        ("not json", None),
    ],
)
def test_the_archive_reads_back_only_a_note(raw, parsed):
    assert _parse_preheat_note(raw) == parsed
