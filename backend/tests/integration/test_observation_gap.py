"""G03 §H7: a gap in BamDude's watch of a running print is a journal event, at four doors.

Spec: vault ``60-specs/g03-ams-usage-spec.md`` §H7 (r9). A restart's seed and the seed that
never came write it first in their replay batch — also when nothing else was held. A new MQTT
client of a running print and a paho reconnect note it, with the print it was noted in, and
report it on the next status frame, ahead of that frame's own facts; the tail rule picks the
archive, so a gap of the print before never lands in the next. Two in a row are one gap.
The accounting readers pass over it.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.models.print_usage_event import (
    EVENT_FEED_RETURN,
    EVENT_OBSERVATION_GAP,
    EVENT_RUNOUT,
    EVENT_SPOOL_LOADED,
    EVENT_START,
    EVENT_TAIL_START,
    EVENT_TRAY_CHANGE,
    KIND_AUTOSWITCH,
    PrintUsageEvent,
)
from backend.app.services import print_usage_journal as journal
from backend.app.services.bambu_mqtt import BambuMQTTClient, ReplayBatch, ReplayFact
from backend.app.utils.usage_attribution import UNKNOWN_FEED

TRAYS = {"ams": {"ams": [{"id": 0, "tray": [{"id": 0, "tray_type": "PLA"}, {"id": 1, "tray_type": "PLA"}]}]}}


def _running(serial="20PGAP01", subtask="sub-a"):
    """A client that watched this print start and is on layer 23, feeding tray 0."""
    c = BambuMQTTClient(ip_address="1.2.3.4", serial_number=serial, access_code="1")
    c._was_running = True
    c._completion_triggered = False
    c.state.state = "RUNNING"
    c.state.layer_num = 23
    c.state.total_layers = 200
    c.state.subtask_id = subtask
    c.state.tray_now = 0
    c.state.last_loaded_tray = 0
    c.state.tray_change_log = [(0, 0)]
    c.state.raw_data = {**TRAYS, "vt_tray": [{"id": 254}, {"id": 255}]}
    c.on_tray_change = MagicMock()
    c.on_usage_event = MagicMock()
    c.on_feed_event = MagicMock()
    c.on_observation_gap = MagicMock()
    return c


def _connect(c) -> None:
    c._client = MagicMock()
    c._client.subscribe.return_value = (0, 1)
    c._prime_kprofile_request = MagicMock()
    c._on_connect(c._client, None, None, 0)


def _report(c, tray=None, layer=None, **fields):
    data = dict(fields)
    if tray is not None:
        data["ams"] = {"tray_now": str(tray)}
    if layer is not None:
        data["layer_num"] = layer
    c._process_message({"print": data})


def _gap_facts(c):
    return [(f.kind, f.tray, f.layer) for batch in c._replay_batches for f in batch.facts]


class TestTheLiveDoors:
    def test_a_reconnect_reports_one_gap_before_the_frames_own_facts(self):
        c = _running()
        order = []
        c.on_observation_gap.side_effect = lambda *a: order.append(("gap", *a))
        c.on_tray_change.side_effect = lambda *a: order.append(("tray", *a))
        _connect(c)
        _connect(c)  # a second reconnect before any frame: the same gap

        _report(c, tray=1, layer=30)
        _report(c, layer=31)

        assert order == [("gap", c.journal_generation(), "sub-a", 30), ("tray", 1, 30)]

    def test_a_command_echo_is_not_the_frame_that_reports_it(self):
        c = _running()
        _connect(c)

        c._process_message({"print": {"command": "ams_filament_setting", "result": "success"}})
        c.on_observation_gap.assert_not_called()
        _report(c)

        c.on_observation_gap.assert_called_once_with(c.journal_generation(), "sub-a", 23)

    def test_a_reconnect_with_no_print_running_notes_nothing(self):
        c = _running()
        c._was_running = False
        _connect(c)

        _report(c, layer=1)

        c.on_observation_gap.assert_not_called()

    def test_a_new_client_reports_the_prior_clients_print_once(self):
        prior = _running(subtask="sub-a")
        successor = BambuMQTTClient(ip_address="1.2.3.4", serial_number="20PGAP01", access_code="1")
        successor.on_tray_change = MagicMock()
        successor.on_feed_event = MagicMock()
        successor.on_observation_gap = MagicMock()
        successor.carry_print_lifecycle_from(prior)
        successor.state.raw_data = prior.state.raw_data
        _connect(successor)  # its first connect adds no second gap

        _report(successor, layer=40)
        _report(successor, layer=41)

        successor.on_observation_gap.assert_called_once_with(prior.journal_generation(), "sub-a", 40)

    def test_a_gap_the_prior_client_had_not_reported_is_the_same_gap(self):
        prior = _running()
        _connect(prior)  # a reconnect, then the swap before any frame
        noted = prior._observation_gap
        successor = BambuMQTTClient(ip_address="1.2.3.4", serial_number="20PGAP01", access_code="1")
        successor.on_observation_gap = MagicMock()
        successor.carry_print_lifecycle_from(prior)

        assert successor._observation_gap == noted

    def test_a_new_client_of_an_idle_printer_notes_nothing(self):
        prior = _running()
        prior._was_running = False
        successor = BambuMQTTClient(ip_address="1.2.3.4", serial_number="20PGAP01", access_code="1")
        successor.carry_print_lifecycle_from(prior)

        assert successor._observation_gap is None

    def test_the_gap_keeps_the_print_it_was_noted_in_when_the_next_one_starts(self):
        """r7 R6-I1: the frame that reports the gap may be the next print's boundary — the
        gap still names the print it was noted in, and the journal drops it there."""
        c = _running()
        _connect(c)
        noted = c.journal_generation()
        c._previous_gcode_state = "FINISH"
        c._was_running = False
        c.state.state = "FINISH"

        _report(c, layer=0, gcode_state="RUNNING", gcode_file="next.3mf", subtask_id="sub-b")

        assert c.on_observation_gap.call_args.args[:2] == (noted, "sub-a")


@pytest.fixture
def joined():
    """A client created mid-print (a process restart): its journal waits for the seed."""
    c = BambuMQTTClient(ip_address="1.2.3.4", serial_number="20PGAP02", access_code="1")
    c._previous_gcode_state = "RUNNING"
    c._previous_gcode_file = "plate.3mf"
    c.state.raw_data = {**TRAYS, "vt_tray": [{"id": 254}, {"id": 255}]}
    c.on_tray_change = MagicMock()
    c.on_usage_event = MagicMock()
    c.on_feed_event = MagicMock()
    c.on_observation_gap = MagicMock()
    c.on_print_running_observed = MagicMock()
    return c


def _running_frame(c, tray=None, layer=40):
    _report(c, tray=tray, layer=layer, gcode_state="RUNNING", gcode_file="plate.3mf", total_layer_num=200)


class TestTheSeedDoors:
    def test_a_seed_with_nothing_held_still_journals_the_gap(self, joined):
        """r5 N-I2: the most common restart — no tray report held — has its gap too."""
        _running_frame(joined, layer=40)

        assert joined.seed_usage_journal(
            joined.journal_generation(), log=[(0, 0)], last_loaded_tray=0, tail_origin=None
        )

        assert _gap_facts(joined) == [("observation_gap", None, 40)]

    def test_the_gap_comes_first_at_the_first_layer_seen_again(self, joined):
        _running_frame(joined, tray=0, layer=40)
        _report(joined, tray=1, layer=44)

        assert joined.seed_usage_journal(
            joined.journal_generation(), log=[(0, 0)], last_loaded_tray=0, tail_origin=None
        )

        assert _gap_facts(joined) == [("observation_gap", None, 40), ("tray_change", 1, 44)]

    def test_a_seed_that_never_came_journals_the_gap_before_its_unknown_feed(self, joined):
        _running_frame(joined, tray=1, layer=40)

        assert joined.abandon_journal_hold(joined.journal_generation())

        assert _gap_facts(joined) == [
            ("observation_gap", None, 40),
            ("tray_change", UNKNOWN_FEED, 0),
            ("tray_change", 1, 40),
        ]

    def test_the_seed_takes_the_gap_a_reconnect_noted_while_it_waited(self, joined):
        _running_frame(joined, layer=40)
        _connect(joined)

        joined.seed_usage_journal(joined.journal_generation(), log=[(0, 0)], last_loaded_tray=0, tail_origin=None)
        _report(joined, layer=41)

        joined.on_observation_gap.assert_not_called()
        assert _gap_facts(joined) == [("observation_gap", None, 40)]


# ── the journal ─────────────────────────────────────────────────────────────


async def _a_print(db, printer_factory, *, subtask_id="sub-a"):
    printer = await printer_factory()
    archive = PrintArchive(
        printer_id=printer.id,
        filename="plate.gcode.3mf",
        print_name="plate",
        file_path="x/plate.gcode.3mf",
        file_size=1,
        status="printing",
        subtask_id=subtask_id,
    )
    db.add(archive)
    await db.commit()
    return printer.id, archive.id


def _client_on(generation, subtask_id="sub-a"):
    client = MagicMock()
    client.journal_generation.return_value = generation
    client.journal_held.return_value = False
    client.open_tail.return_value = None
    client.state.subtask_id = subtask_id
    client.take_replay_batches.return_value = []
    return client


async def _events(db, archive_id):
    db.expire_all()
    rows = (
        await db.execute(
            select(PrintUsageEvent.event, PrintUsageEvent.layer_num, PrintUsageEvent.global_tray_id)
            .where(PrintUsageEvent.archive_id == archive_id)
            .order_by(PrintUsageEvent.id)
        )
    ).all()
    return [tuple(r) for r in rows]


async def _gap(db, printer_id, generation, layer, subtask_id="sub-a"):
    async with journal.journal_lock(printer_id):
        return await journal.handle_observation_gap(
            db, printer_id=printer_id, layer_num=layer, generation=generation, subtask_id=subtask_id
        )


class TestTheJournal:
    async def test_the_gap_lands_in_the_archive_bound_to_its_print(self, db_session, printer_factory):
        printer_id, archive_id = await _a_print(db_session, printer_factory)
        journal.bind_tail_owner(printer_id, archive_id, 7)
        with patch("backend.app.services.printer_manager.printer_manager") as pm:
            pm.get_client.return_value = _client_on(7)
            assert await _gap(db_session, printer_id, 7, 30)

        assert await _events(db_session, archive_id) == [(EVENT_OBSERVATION_GAP, 30, None)]
        journal.forget_tail_state(printer_id)

    async def test_two_gaps_with_nothing_between_are_one(self, db_session, printer_factory):
        printer_id, archive_id = await _a_print(db_session, printer_factory)
        with patch("backend.app.services.printer_manager.printer_manager") as pm:
            pm.get_client.return_value = _client_on(7)
            assert await _gap(db_session, printer_id, 7, 30)
            assert not await _gap(db_session, printer_id, 7, 35)
            await journal.record_event(
                db_session, printer_id=printer_id, archive_id=archive_id, layer_num=36,
                event=EVENT_TRAY_CHANGE, global_tray_id=1,
            )  # fmt: skip
            await db_session.commit()
            assert await _gap(db_session, printer_id, 7, 40)

        assert [e[0] for e in await _events(db_session, archive_id)] == [
            EVENT_OBSERVATION_GAP,
            EVENT_TRAY_CHANGE,
            EVENT_OBSERVATION_GAP,
        ]

    async def test_a_gap_of_a_print_the_client_left_is_dropped(self, db_session, printer_factory):
        """r7 R6-I1: noted in print A, reported by B's boundary frame — never in B's journal."""
        printer_id, archive_id = await _a_print(db_session, printer_factory, subtask_id="sub-b")
        with patch("backend.app.services.printer_manager.printer_manager") as pm:
            pm.get_client.return_value = _client_on(8, "sub-b")
            assert not await _gap(db_session, printer_id, 7, 0)

        assert await _events(db_session, archive_id) == []

    async def test_a_reconnect_of_an_adopted_print_lands_in_its_archive(self, db_session, printer_factory):
        """r8 R7-M1: adoption moves the journal generation; the gap noted after it is that print's."""
        printer_id, archive_id = await _a_print(db_session, printer_factory)
        client = _running()
        client._journal_generation = 4  # the adoption's own generation
        journal.bind_tail_owner(printer_id, archive_id, 4)
        _connect(client)
        noted = client._observation_gap
        with patch("backend.app.services.printer_manager.printer_manager") as pm:
            pm.get_client.return_value = _client_on(4)
            assert await _gap(db_session, printer_id, noted[0], 23, noted[1])

        assert await _events(db_session, archive_id) == [(EVENT_OBSERVATION_GAP, 23, None)]
        journal.forget_tail_state(printer_id)

    async def test_a_replay_writes_its_gap_first(self, db_session, printer_factory):
        printer_id, archive_id = await _a_print(db_session, printer_factory)
        batch = ReplayBatch(
            5,
            "sub-a",
            (
                ReplayFact("observation_gap", None, 40, True, (None, None)),
                ReplayFact("tray_change", 1, 44, False, (None, None)),
            ),
        )
        with patch("backend.app.services.printer_manager.printer_manager") as pm:
            pm.get_client.return_value = _client_on(5)
            assert await journal._write_replay_batch(db_session, printer_id, batch) == 2
            await db_session.commit()

        assert await _events(db_session, archive_id) == [(EVENT_OBSERVATION_GAP, 40, None), (EVENT_TRAY_CHANGE, 44, 1)]

    async def test_a_gap_alone_that_could_not_be_written_states_no_unknown_feed(self, db_session, printer_factory):
        printer_id, archive_id = await _a_print(db_session, printer_factory)
        batch = ReplayBatch(5, "sub-a", (ReplayFact("observation_gap", None, 40, True, (None, None)),))
        client = _client_on(5)
        with patch("backend.app.services.printer_manager.printer_manager") as pm:
            pm.get_client.return_value = client
            await journal._state_unrecorded(
                printer_id, journal._PendingReplay(batch, archive_id), reason="write_failed"
            )

        client.state_feed_unknown_from.assert_not_called()
        assert await _events(db_session, archive_id) == []


# ── the readers pass over it ────────────────────────────────────────────────


def _ev(i, event, layer, tray=None, *, kind=None, spool=None, occupied=None):
    return SimpleNamespace(
        id=i,
        printer_id=1,
        archive_id=1,
        event=event,
        layer_num=layer,
        global_tray_id=tray,
        kind=kind,
        spool_id=spool,
        spoolman_spool_id=None,
        slot_occupied=occupied,
    )


# Tray 0 runs out at 50, the backup 1 feeds, 0 is refilled and fed again; tray 2 runs a tail,
# is refilled during it and the feed comes back to it; then tray 1 again.
JOURNAL = [
    _ev(1, EVENT_START, 0, 0, spool=10),
    _ev(2, EVENT_RUNOUT, 50, 0, kind=KIND_AUTOSWITCH, spool=10, occupied=True),
    _ev(3, EVENT_TRAY_CHANGE, 50, 1, spool=11),
    _ev(4, EVENT_SPOOL_LOADED, 60, 0, spool=12, occupied=True),
    _ev(5, EVENT_TRAY_CHANGE, 80, 0, spool=12),
    _ev(6, EVENT_TAIL_START, 90, 2, spool=13),
    _ev(7, EVENT_SPOOL_LOADED, 92, 2, spool=14, occupied=True),
    _ev(8, EVENT_FEED_RETURN, 94, 2, spool=13),
    _ev(9, EVENT_TRAY_CHANGE, 97, 1, spool=11),
]


def _with_gaps():
    """The same journal with a gap after each of its rows (ids between theirs)."""
    out = []
    for e in JOURNAL:
        out.append(e)
        out.append(_ev(e.id + 0.5, EVENT_OBSERVATION_GAP, e.layer_num))
    return out


def _ids(result):
    return [getattr(e, "id", e) for e in result]


def test_every_reader_answers_the_same_with_the_gap():
    from backend.app.services.usage_tracker import journal_boundaries_for_tray
    from backend.app.utils import usage_attribution as ua

    plain, gapped = JOURNAL, _with_gaps()
    chronology = [(0, 0), (1, 50), (0, 80), (2, 88), (1, 97)]

    def episodes(events):
        return [(ep.start.id, getattr(ep.close, "id", None)) for ep in journal.tail_episodes(events)]

    assert episodes(gapped) == episodes(plain)
    assert (journal.open_tail_episode(gapped) is None) == (journal.open_tail_episode(plain) is None)
    assert _ids(e for e in journal.without_stale_refill_runouts(gapped) if e.event != EVENT_OBSERVATION_GAP) == _ids(
        journal.without_stale_refill_runouts(plain)
    )
    assert ua.chronology_with_journal(chronology, gapped) == ua.chronology_with_journal(chronology, plain)
    assert ua.chronology_with_journal(None, gapped) == ua.chronology_with_journal(None, plain)
    assert ua.feed_intervals(chronology, gapped) == ua.feed_intervals(chronology, plain)
    assert ua.tail_owned_ids(gapped, journal.tail_episodes(gapped)) == ua.tail_owned_ids(
        plain, journal.tail_episodes(plain)
    )
    for tray in (0, 1, 2):
        assert journal_boundaries_for_tray(gapped, tray) == journal_boundaries_for_tray(plain, tray)


def test_the_remaining_readers_answer_the_same_with_the_gap():
    """r1 H-7: the readers outside the chronology — what the remain% path leaves alone, the reconcile's
    unseen runout, the re-arm seed — read the gap row as nothing."""
    from backend.app.services.usage_tracker import (
        journal_touched_trays,
        unobserved_autoswitch_runouts,
        unobserved_autoswitch_trays,
    )
    from backend.tests.unit.services.test_usage_tracker_runout import _switched_raw

    plain, gapped = JOURNAL, _with_gaps()
    assert journal_touched_trays(gapped) == journal_touched_trays(plain)
    state = SimpleNamespace(raw_data=_switched_raw())
    assert journal.stale_runouts_to_seed(gapped, state) == journal.stale_runouts_to_seed(plain, state)

    # Tray 0's reel ran out unseen: no runout journaled, the printer's mapping moved to tray 1.
    unseen = [_ev(1, EVENT_START, 0, 0, spool=10), _ev(2, EVENT_TRAY_CHANGE, 7, 0, spool=10)]
    unseen_gapped = [unseen[0], _ev(1.5, EVENT_OBSERVATION_GAP, 3), unseen[1], _ev(2.5, EVENT_OBSERVATION_GAP, 7)]

    def trays(events):
        return unobserved_autoswitch_trays(
            journal_events=events, dispatched_mapping=[0], raw_data=_switched_raw(), layout=None
        )

    def reels(events):
        found = unobserved_autoswitch_runouts(
            printer_id=1,
            archive_id=1,
            trays=trays(events),
            journal_events=events,
            charged=[],
            layout=None,
            spool_assignments={},
        )
        return [(r.global_tray_id, r.spool_id) for r in found]

    assert trays(unseen_gapped) == trays(unseen) == [(0, 1)]
    assert reels(unseen_gapped) == reels(unseen) == [(0, 10)]


def test_the_diagnostics_timeline_names_the_gap():
    from backend.app.services.farm_diagnostics.timeline import USAGE_EVENTS

    assert EVENT_OBSERVATION_GAP in USAGE_EVENTS
