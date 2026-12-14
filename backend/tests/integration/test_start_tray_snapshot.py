"""What stood in the trays when a print started, and where each tray feeds (G03 §H0, §H8).

The accounting of a multi-filament print reads its chronology tray by tray against the start: which
filament a backup and a mapped tray held, whether a tray was empty at layer 0, which trays share a feed
path. One snapshot holds it, written once at the start boundary for both inventory writers, restored with
the session, and the start-boundary flag ``start_seen`` says whether the start was seen before any layer.
The start context is forgotten once both writers read it, by the print's identity.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from backend.app.models.active_print_session import ActivePrintSession
from backend.app.services import usage_tracker
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.usage_tracker import (
    PrintSession,
    _active_sessions,
    _tray_change_locks,
    forget_finished_session,
    on_print_start,
    persist_session,
    restore_session,
    start_snapshot_of,
)
from backend.app.utils.direct_rack import RackHotend, RackState
from backend.app.utils.tray_ids import NO_LAYOUT, AmsType, TrayLayout
from backend.app.utils.usage_attribution import (
    UNKNOWN_FEED,
    empty_at_start,
    feed_path,
    path_at_start,
    start_seen_of,
    start_tray_snapshot,
)

pytestmark = pytest.mark.integration

SINGLE = TrayLayout(units=((0, AmsType.AMS),))
DUAL = TrayLayout(units=((0, AmsType.AMS), (1, AmsType.AMS)))
RACK = TrayLayout(units=((32, AmsType.ZMULTI_A), (0, AmsType.AMS)), direct_rack=True, rack_size=6)


@pytest.fixture(autouse=True)
def _clean_memory():
    _active_sessions.clear()
    _tray_change_locks.clear()
    yield
    _active_sessions.clear()
    _tray_change_locks.clear()


class TestFeedPath:
    def test_a_single_nozzle_printer_has_one_path_the_external_holder_too(self):
        assert {feed_path(t, layout=SINGLE) for t in (0, 3, 254)} == {0}
        # The extruder map is filled whatever the nozzle count: a single nozzle never reads it.
        assert feed_path(254, layout=SINGLE, extruder_map={"0": 1}) == 0

    def test_a_dual_nozzle_printer_feeds_by_extruder(self):
        kw = {"layout": DUAL, "extruder_map": {"0": 1, "1": 0}, "dual_nozzle": True}
        assert feed_path(2, **kw) == 1
        assert feed_path(5, **kw) == 0
        assert (feed_path(254, **kw), feed_path(255, **kw)) == (1, 0)

    def test_behind_the_track_switch_an_ams_has_no_path(self):
        kw = {"layout": DUAL, "extruder_map": {"0": 1}, "dual_nozzle": True, "fts_installed": True}
        assert feed_path(2, **kw) is None
        assert feed_path(255, **kw) == 0

    def test_an_ams_the_map_does_not_name_is_unknown(self):
        assert feed_path(5, layout=DUAL, extruder_map={"0": 1}, dual_nozzle=True) is None

    def test_a_direct_rack_feeds_by_dock(self):
        rack = RackState(hotends=(RackHotend(addr=2, exists=True, bind_ams=(0,)),))
        # Rack slot k is dock k; external input v dock 255 - v; a sub-AMS the hotend whose bind_ams names it.
        assert feed_path(28 + 4, layout=RACK, rack=rack) == 4
        assert feed_path(255, layout=RACK, rack=rack) == 0
        assert feed_path(253, layout=RACK, rack=rack) == 2
        assert feed_path(1, layout=RACK, rack=rack) == 2
        assert feed_path(1, layout=RACK, rack=RackState()) is None

    def test_no_tray_has_no_path(self):
        assert feed_path(UNKNOWN_FEED, layout=SINGLE) is None
        assert feed_path(None, layout=SINGLE) is None


RAW = {
    "ams": [
        {
            "id": 0,
            "tray": [
                {"id": 0, "tray_type": "PLA", "tray_color": "FF0000FF", "tray_info_idx": "GFA00"},
                {"id": 1, "tray_type": "", "tray_color": "", "tray_info_idx": ""},
                {"id": 2, "tray_type": "PETG", "tray_color": "00FF00FF", "tray_info_idx": "GFG00"},
            ],
        }
    ],
    "vt_tray": [{"id": "254", "tray_type": "TPU", "tray_color": "000000FF", "tray_info_idx": "GFU01"}],
}


class TestTheSnapshot:
    def test_every_tray_is_recorded_with_its_presence_and_path(self):
        snap = start_tray_snapshot(RAW, start_seen=True, presence={0: True, 1: False}, layout=SINGLE)

        assert snap["start_seen"] is True
        assert snap["trays"]["0"] == {
            "present": True,
            "type": "PLA",
            "color": "FF0000FF",
            "idx": "GFA00",
            "path": 0,
        }
        assert snap["trays"]["1"]["present"] is False
        # The AMS sensor said nothing about slot 2: unknown, not empty. The external holder's flag is never read.
        assert snap["trays"]["2"]["present"] is None
        assert snap["trays"]["254"]["present"] is None
        assert snap["trays"]["254"]["type"] == "TPU"

    def test_empty_only_on_the_presence_bit(self):
        snap = start_tray_snapshot(RAW, start_seen=True, presence={0: True, 1: False}, layout=SINGLE)

        assert empty_at_start(snap, 1) is True
        assert empty_at_start(snap, 2) is False
        assert empty_at_start(snap, 254) is False
        assert empty_at_start(None, 1) is False

    def test_a_session_without_a_snapshot_knows_no_path(self):
        assert path_at_start(None, 0) is None
        assert start_seen_of(None) is False
        snap = start_tray_snapshot(RAW, start_seen=False, presence={}, layout=NO_LAYOUT)
        assert path_at_start(snap, 0) == 0
        assert start_seen_of(snap) is False

    def test_a_multi_colour_tray_keeps_its_stops(self):
        raw = {"ams": [{"id": 0, "tray": [{"id": 0, "tray_type": "PLA", "cols": ["FF0000FF", "0000FFFF"]}]}]}

        snap = start_tray_snapshot(raw, start_seen=True, presence={}, layout=SINGLE)

        assert snap["trays"]["0"]["cols"] == ["FF0000FF", "0000FFFF"]


def _manager(raw: dict, *, tray_now: int = 0) -> MagicMock:
    state = MagicMock()
    state.raw_data = raw
    state.tray_now = tray_now
    state.tray_change_log = [(tray_now, 0)]
    state.ams_extruder_map = {}
    state.fila_switch = None
    pm = MagicMock()
    pm.get_status.return_value = state
    pm.get_client.return_value = None
    pm.tray_layout.return_value = SINGLE
    return pm


class TestOneCaptureOneHome:
    @pytest.mark.asyncio
    async def test_written_at_the_start_and_restored_with_the_session(self, db_session, printer_factory):
        pid = (await printer_factory()).id

        await on_print_start(pid, {"subtask_name": "bin.3mf"}, _manager(RAW), db=db_session, start_seen=True)

        written = _active_sessions[pid].tray_snapshot_start
        assert written["start_seen"] is True and written["trays"]["0"]["type"] == "PLA"
        row = await db_session.get(ActivePrintSession, pid)
        assert row.tray_snapshot_start == written

        _active_sessions.clear()
        await restore_session(db_session, pid)
        assert _active_sessions[pid].tray_snapshot_start == written

    @pytest.mark.asyncio
    async def test_spoolman_mode_writes_it_on_the_row_too(self, db_session, printer_factory):
        pid = (await printer_factory()).id

        await on_print_start(
            pid,
            {"subtask_name": "bin.3mf"},
            _manager(RAW),
            db=db_session,
            spoolman_owns_usage=True,
            archive_identity="arch-a",
            start_seen=True,
        )

        assert pid not in _active_sessions
        snap = await start_snapshot_of(db_session, pid, "arch-a")
        assert snap is not None and snap["trays"]["2"]["type"] == "PETG"

    @pytest.mark.asyncio
    async def test_the_snapshot_is_the_starts_not_a_later_state(self, db_session, printer_factory):
        """A slow 3MF download in Spoolman mode: the row written later knows only what the start saw (M6)."""
        pid = (await printer_factory()).id
        pm = _manager(RAW)

        await on_print_start(pid, {"subtask_name": "bin.3mf"}, pm, db=db_session, archive_identity="arch-a")
        pm.get_status.return_value.raw_data = {"ams": [{"id": 0, "tray": [{"id": 0, "tray_type": "ABS"}]}]}

        snap = await start_snapshot_of(db_session, pid, "arch-a")
        assert snap["trays"]["0"]["type"] == "PLA"

    @pytest.mark.asyncio
    async def test_an_adoption_writes_a_snapshot_not_seen(self, db_session, printer_factory):
        pid = (await printer_factory()).id

        await on_print_start(pid, {"subtask_name": "bin.3mf"}, _manager(RAW), db=db_session, archive_identity="a")

        assert start_seen_of(_active_sessions[pid].tray_snapshot_start) is False

    @pytest.mark.asyncio
    async def test_another_executions_row_lends_no_snapshot(self, db_session, printer_factory):
        pid = (await printer_factory()).id
        await on_print_start(pid, {"subtask_name": "b.3mf"}, _manager(RAW), db=db_session, archive_identity="arch-b")

        assert await start_snapshot_of(db_session, pid, "arch-a") is None
        assert await start_snapshot_of(db_session, pid, None) is None


def _session(printer_id: int, identity: str | None, started: datetime) -> PrintSession:
    return PrintSession(
        printer_id=printer_id,
        print_name="bin.3mf",
        started_at=started,
        archive_identity=identity,
        owner_tracked=True,
        tray_snapshot_start={"version": 1, "start_seen": True, "trays": {}},
    )


async def _rows(db) -> list[ActivePrintSession]:
    db.expire_all()
    return list((await db.execute(select(ActivePrintSession))).scalars().all())


class TestForgottenByIdentity:
    @pytest.mark.asyncio
    async def test_the_finished_prints_row_session_and_lock_go(self, db_session, printer_factory):
        pid = (await printer_factory()).id
        session = _session(pid, "arch-a", datetime.now(timezone.utc))
        _active_sessions[pid] = session
        _tray_change_locks[pid] = asyncio.Lock()
        await persist_session(db_session, session)

        await forget_finished_session(db_session, pid, "arch-a", still_current=lambda: False)

        assert await _rows(db_session) == []
        assert pid not in _active_sessions and pid not in _tray_change_locks

    @pytest.mark.asyncio
    async def test_a_newer_starts_row_stays(self, db_session, printer_factory):
        """The Spoolman report of print A ran after the next start wrote its own row: A takes nothing of B's."""
        pid = (await printer_factory()).id
        newer = _session(pid, "arch-b", datetime.now(timezone.utc))
        _active_sessions[pid] = newer
        lock = _tray_change_locks[pid] = asyncio.Lock()
        await persist_session(db_session, newer)

        assert await start_snapshot_of(db_session, pid, "arch-a") is None
        await forget_finished_session(db_session, pid, "arch-a", still_current=lambda: True)

        assert [r.archive_identity for r in await _rows(db_session)] == ["arch-b"]
        assert _active_sessions[pid] is newer and _tray_change_locks[pid] is lock


class TestForgottenWithoutIdentity:
    @pytest.mark.asyncio
    async def test_on_the_current_token_everything_goes(self, db_session, printer_factory):
        pid = (await printer_factory()).id
        session = _session(pid, None, datetime.now(timezone.utc))
        _active_sessions[pid] = session
        _tray_change_locks[pid] = asyncio.Lock()
        await persist_session(db_session, session)

        await forget_finished_session(db_session, pid, None, still_current=lambda: True)

        assert await _rows(db_session) == []
        assert pid not in _active_sessions and pid not in _tray_change_locks

    @pytest.mark.asyncio
    async def test_after_a_newer_start_nothing_goes(self, db_session, printer_factory):
        """Also the stopping process: the fence answers no, and the row stays for the restart path."""
        pid = (await printer_factory()).id
        newer = _session(pid, None, datetime.now(timezone.utc))
        _active_sessions[pid] = newer
        lock = _tray_change_locks[pid] = asyncio.Lock()
        await persist_session(db_session, newer)

        await forget_finished_session(db_session, pid, None, still_current=lambda: False)

        assert len(await _rows(db_session)) == 1
        assert _active_sessions[pid] is newer and _tray_change_locks[pid] is lock

    @pytest.mark.asyncio
    async def test_a_start_writing_after_the_fence_keeps_its_row(self, db_session, printer_factory, monkeypatch):
        pid = (await printer_factory()).id
        started = datetime.now(timezone.utc)
        await persist_session(db_session, _session(pid, None, started))
        original = usage_tracker.clear_persisted_snapshot

        async def a_start_lands_first(db, printer_id, snapshot):
            await persist_session(db, _session(printer_id, None, started + timedelta(seconds=5)))
            await db.commit()
            return await original(db, printer_id, snapshot)

        monkeypatch.setattr(usage_tracker, "clear_persisted_snapshot", a_start_lands_first)

        await forget_finished_session(db_session, pid, None, still_current=lambda: True)

        rows = await _rows(db_session)
        assert [r.started_at for r in rows] == [(started + timedelta(seconds=5)).replace(tzinfo=None)]


def _client() -> BambuMQTTClient:
    c = BambuMQTTClient(ip_address="192.0.2.1", serial_number="START-SEEN", access_code="test")
    c.on_print_start = MagicMock()
    c.on_print_running_observed = MagicMock()
    c.on_print_complete = MagicMock()
    return c


def push(c, **data):
    c._process_message({"print": data})


def _seen(c) -> bool:
    c.on_print_start.assert_called_once()
    return c.on_print_start.call_args.args[0]["_print_observation"].start_seen


def _reconnect(c) -> None:
    c._client = MagicMock()
    c._client.subscribe.return_value = (0, 1)
    c._prime_kprofile_request = MagicMock()
    c._on_connect(c._client, None, None, 0)


class TestStartSeen:
    def test_a_start_watched_through_prepare_is_seen(self):
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
        push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200", layer_num=1, total_layer_num=20)

        assert _seen(c) is True

    def test_a_frame_without_a_layer_right_after_prepare_is_seen(self):
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
        push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200")

        assert _seen(c) is True

    def test_a_start_first_seen_at_layer_40_is_not(self):
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200", layer_num=40, total_layer_num=90)

        assert _seen(c) is False

    def test_after_a_reconnect_a_sparse_running_frame_is_not_seen(self):
        """The window opened on IDLE survives the reconnect; the connection itself watched nothing."""
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        _reconnect(c)
        push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200")

        assert _seen(c) is False

    def test_a_reconnect_during_prepare_then_layer_one_is_seen(self):
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        _reconnect(c)
        push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
        push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200", layer_num=1, total_layer_num=20)

        assert _seen(c) is True

    def test_the_previous_prints_last_layer_is_no_layer_of_this_one(self):
        """An H2S repeats the layer the previous print ended on in the first frame after a start."""
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=1, total_layer_num=357)
        push(c, layer_num=357)
        push(c, gcode_state="FINISH")
        c.on_print_start.reset_mock()
        push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200", layer_num=357, total_layer_num=20)

        assert _seen(c) is True

    def test_a_new_run_id_alone_is_never_seen(self):
        """The boundary saw no start, only another id at layer 1: its verdict is no observed start."""
        c = _client()
        push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
        push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=1, total_layer_num=10)
        push(c, layer_num=5)
        c.on_print_start.reset_mock()
        push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="300", layer_num=1, total_layer_num=10)

        assert c.on_print_start.call_args.args[0]["_print_observation"].verdict == "different_client_run_id"
        assert _seen(c) is False
