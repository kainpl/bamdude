"""A late timelapse boundary keeps sizes, and an unread one is read again during the print (upstream #3788, #3412).

A P1S writes its AVI from the first layer on. A boundary read DURING the print —
after a restart, or read again because the card did not answer at the start —
can therefore already hold the print's own video, and the scan after the print
then found nothing new. A late boundary now keeps each recording's size: one
whose size changed since is this print's. A start boundary keeps its plain rule.

And a boundary read off a card that did not answer at print start is read again
during the print, in rounds that back off and end after a few failures, so the
scan may attach by itself on every model rather than leaving it to the operator.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import queue_sources, timelapse_baseline as tb


class _Printer:
    id = 5
    name = "P1S"
    ip_address = "127.0.0.1"
    access_code = "12345678"
    model = "P1S"
    connector_identity = "printer-identity"


def _v(name: str, size: int | None = None) -> dict:
    entry = {"name": name, "path": f"/timelapse/{name}", "is_directory": False}
    if size is not None:
        entry["size"] = size
    return entry


def _key(name: str) -> str:
    return f"external:/timelapse/{name}"


@pytest.fixture(autouse=True)
def _fresh():
    from backend.app import main

    def clear():
        main._timelapse_baselines.clear()
        main._untrusted_timelapse_baselines.clear()
        main._timelapse_baseline_owners.clear()
        for task in main._timelapse_baseline_rereads.values():
            task.cancel()
        main._timelapse_baseline_rereads.clear()

    clear()
    yield
    clear()


# -- the rule ------------------------------------------------------------------


class TestStillVouched:
    def test_a_start_boundary_keeps_every_recording(self):
        assert tb.still_vouched({_key("a.avi")}, None, [_v("a.avi", 900)]) == {_key("a.avi")}

    def test_a_recording_whose_size_changed_since_a_late_list_is_the_prints(self):
        baseline = {_key("old.avi"), _key("ours.avi")}
        sizes = {_key("old.avi"): 500, _key("ours.avi"): 100}
        videos = [_v("old.avi", 500), _v("ours.avi", 4_000)]
        assert tb.still_vouched(baseline, sizes, videos) == {_key("old.avi")}

    def test_a_recording_without_a_recorded_or_listed_size_stays_old(self):
        baseline = {_key("a.avi"), _key("b.avi")}
        sizes = {_key("a.avi"): 100}
        assert tb.still_vouched(baseline, sizes, [_v("a.avi"), _v("b.avi", 9_000)]) == baseline

    def test_a_recording_no_longer_listed_stays(self):
        assert tb.still_vouched({_key("gone.avi")}, {_key("gone.avi"): 1}, []) == {_key("gone.avi")}


class TestLateSizes:
    def test_only_a_late_record_lets_sizes_count(self):
        start = tb.record({"a.avi"}, trusted=True, taken=tb.TAKEN_AT_START, entries=[_v("a.avi", 10)])
        late = tb.record({"a.avi"}, trusted=True, taken=tb.TAKEN_LATE, entries=[_v("a.avi", 10), _v("b.avi")])
        assert tb.late_sizes({tb.KEY: start}) is None
        assert tb.late_sizes({tb.KEY: late}) == {_key("a.avi"): 10}

    def test_a_malformed_or_missing_record_has_none(self):
        assert tb.late_sizes(None) is None
        assert tb.late_sizes({tb.KEY: {"taken": tb.TAKEN_LATE}}) is None


# -- the capture keeps them, a start capture does not -------------------------


async def _capture(videos: list[dict], *, taken: str, answered: bool = True):
    from backend.app import main
    from backend.app.services import timelapse_files

    async def listing(printer, **_kwargs):
        timelapse_files._listing_answered[printer.id] = answered
        return videos, "/timelapse"

    with (
        patch("backend.app.main._list_timelapse_videos", side_effect=listing),
        patch("backend.app.main._start_timelapse_baseline_reread") as reread,
    ):
        await main._capture_timelapse_baseline_at_start(_Printer(), _Printer.id, MagicMock(), taken=taken)
    return reread


@pytest.mark.asyncio
async def test_a_late_capture_keeps_each_recordings_size():
    from backend.app import main

    await _capture([_v("ours.avi", 100)], taken=tb.TAKEN_LATE)
    assert main._timelapse_baseline_owners[_Printer.id][3] == {_key("ours.avi"): 100}


@pytest.mark.asyncio
async def test_a_start_capture_keeps_no_sizes():
    from backend.app import main

    await _capture([_v("old.avi", 100)], taken=tb.TAKEN_AT_START)
    assert main._timelapse_baseline_owners[_Printer.id][3] is None


@pytest.mark.asyncio
async def test_only_an_unread_capture_is_read_again():
    reread = await _capture([], taken=tb.TAKEN_AT_START, answered=False)
    reread.assert_called_once()
    reread = await _capture([_v("old.avi", 1)], taken=tb.TAKEN_AT_START, answered=True)
    reread.assert_not_called()


def test_completion_takes_the_sizes_with_the_boundary_and_ends_the_reread():
    from backend.app import main

    task = MagicMock(done=MagicMock(return_value=False))
    main._timelapse_baselines[_Printer.id] = {_key("ours.avi")}
    main._timelapse_baseline_owners[_Printer.id] = (
        "ARCHIVE",
        queue_sources.current_epoch(),
        {"external": "answered"},
        {_key("ours.avi"): 100},
    )
    main._timelapse_baseline_rereads[_Printer.id] = task

    assert main._take_timelapse_baseline(_Printer.id, archive_identity="ARCHIVE") == (
        {_key("ours.avi")},
        True,
        {"external": "answered"},
        {_key("ours.avi"): 100},
    )
    task.cancel.assert_called_once()
    assert _Printer.id not in main._timelapse_baseline_rereads


# -- the scan counts a recording that changed size ----------------------------


def _scan_mocks(extra_data: dict | None = None):
    archive = MagicMock(
        id=1, timelapse_path=None, printer_id=_Printer.id, recovery_identity="ARCHIVE", extra_data=extra_data or {}
    )
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=_Printer())))
    session.get = AsyncMock(return_value=_Printer())
    service = MagicMock()
    service.get_archive = AsyncMock(return_value=archive)
    service.attach_timelapse = AsyncMock(return_value=True)
    return session, service


async def _scan(videos: list[dict], baseline, *, sizes=None, extra_data=None):
    from backend.app import main

    session, service = _scan_mocks(extra_data)
    with (
        patch("backend.app.main.async_session", return_value=session),
        patch("backend.app.main._list_timelapse_videos", new=AsyncMock(return_value=(videos, "/timelapse"))),
        patch("backend.app.main._last_recording_path", return_value=""),
        patch("backend.app.main.ws_manager", MagicMock(send_archive_updated=AsyncMock())),
        patch("backend.app.main.asyncio.sleep", new_callable=AsyncMock),
        patch("backend.app.main.ArchiveService", return_value=service),
        patch("backend.app.main.read_timelapse_video", new=AsyncMock(return_value=b"video")),
        patch("backend.app.main.remove_recording_after_attach", new=AsyncMock()),
        patch("backend.app.services.archive_media.primary_token", new=AsyncMock(return_value=None)),
        patch.object(tb, "storage_epoch", new=AsyncMock(return_value="EPOCH")),
    ):
        await main._scan_for_timelapse_with_retries(1, baseline, baseline_sizes=sizes)
    return service


@pytest.mark.asyncio
async def test_the_prints_own_video_in_a_late_list_is_attached_once_it_grew():
    """#3788: the late list held the P1S's AVI at 100 bytes; it is 4 kB at completion."""
    service = await _scan(
        [_v("old.avi", 500), _v("ours.avi", 4_000)],
        {_key("old.avi"), _key("ours.avi")},
        sizes={_key("old.avi"): 500, _key("ours.avi"): 100},
    )
    service.attach_timelapse.assert_awaited_once()
    assert service.attach_timelapse.await_args.args[2] == "ours.avi"


@pytest.mark.asyncio
async def test_a_size_change_among_several_new_recordings_guesses_nothing():
    """A changed size may also be the PREVIOUS print's video, still being encoded at the late
    read (review r1 L3): beside another new recording, with the printer naming neither, the
    first of them would be a guess — nothing is attached, Scan for timelapse stays."""
    service = await _scan(
        [_v("previous.mp4", 9_000), _v("ours.mp4", 4_000)],
        {_key("previous.mp4")},
        sizes={_key("previous.mp4"): 3_000},
    )
    service.attach_timelapse.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sizes",
    [None, {_key("old.avi"): 500}],
    ids=["start boundary", "late list, no size changed"],
)
async def test_without_a_size_change_several_new_recordings_keep_the_plain_rule(sizes):
    """Only a size change makes the pick refuse to guess (review r2): a start boundary, or a
    late list in which nothing changed size, takes the first new recording as before."""
    service = await _scan(
        [_v("old.avi", 500), _v("first.avi", 4_000), _v("second.avi", 4_000)],
        {_key("old.avi")},
        sizes=sizes,
    )
    service.attach_timelapse.assert_awaited_once()
    assert service.attach_timelapse.await_args.args[2] == "first.avi"


@pytest.mark.asyncio
async def test_a_late_list_whose_recordings_did_not_change_attaches_nothing():
    service = await _scan(
        [_v("old.avi", 500)],
        {_key("old.avi")},
        sizes={_key("old.avi"): 500},
    )
    service.attach_timelapse.assert_not_called()


@pytest.mark.asyncio
async def test_a_start_boundary_never_counts_a_size_change():
    service = await _scan([_v("old.avi", 9_000)], {_key("old.avi")}, sizes=None)
    service.attach_timelapse.assert_not_called()


@pytest.mark.asyncio
async def test_a_late_list_kept_with_the_archive_brings_its_sizes_after_a_restart():
    address = tb.Address("ARCHIVE", _Printer.connector_identity, "EPOCH")
    late = tb.record(
        {"ours.avi"},
        trusted=True,
        taken=tb.TAKEN_LATE,
        entries=[_v("ours.avi", 100)],
        media={"external": "answered", "internal": "not_asked"},
        address=address,
    )
    service = await _scan([_v("ours.avi", 4_000)], None, extra_data={tb.KEY: late})
    service.attach_timelapse.assert_awaited_once()
    assert service.attach_timelapse.await_args.args[2] == "ours.avi"


# -- the re-read ---------------------------------------------------------------


def _state(*, connected=True, state="RUNNING", timelapse=True):
    return SimpleNamespace(connected=connected, state=state, timelapse=timelapse)


def _unread(archive_identity: str | None = "ARCHIVE") -> set[str]:
    from backend.app import main

    keys: set[str] = set()
    main._timelapse_baselines[_Printer.id] = keys
    main._untrusted_timelapse_baselines.add(_Printer.id)
    main._timelapse_baseline_owners[_Printer.id] = (archive_identity, queue_sources.current_epoch(), {}, None)
    return keys


async def _reread(keys, *, listings, states=None, saved=True, archive_id=1, may_run=None):
    """Run the re-read to its end. ``listings`` — per round ``(videos, answered)``; ``states`` — per round check."""
    from backend.app import main
    from backend.app.services import timelapse_files

    listings = list(listings)
    states = list(states or [])
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)

    async def listing(printer, **_kwargs):
        videos, answered = listings.pop(0)
        timelapse_files._listing_answered[printer.id] = answered
        timelapse_files._listing_media[printer.id] = {"external": "answered" if answered else "unavailable"}
        return videos, "/timelapse" if videos else None

    def status(_pid):
        return states.pop(0) if states else _state()

    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock()
    session.get = AsyncMock(return_value=_Printer())
    save = AsyncMock(return_value=saved)
    with (
        patch("backend.app.main.asyncio.sleep", side_effect=sleep),
        patch("backend.app.main.async_session", return_value=session),
        patch("backend.app.main._list_timelapse_videos", side_effect=listing) as listed,
        patch("backend.app.main.printer_manager.get_status", side_effect=status),
        patch.object(tb, "save", new=save),
        patch.object(tb, "storage_epoch", new=AsyncMock(return_value="EPOCH")),
    ):
        await main._reread_timelapse_baseline(
            _Printer.id,
            keys,
            archive_id=archive_id,
            archive_identity="ARCHIVE",
            epoch=queue_sources.current_epoch(),
            may_run=may_run,
        )
    return SimpleNamespace(sleeps=sleeps, listed=listed, save=save)


@pytest.mark.asyncio
async def test_an_unread_boundary_read_during_the_print_becomes_a_trusted_late_one():
    from backend.app import main

    keys = _unread()
    run = await _reread(keys, listings=[([_v("old.avi", 500), _v("ours.avi", 100)], True)])

    stored = run.save.await_args.args[3]
    assert (stored["taken"], stored["trusted"]) == (tb.TAKEN_LATE, True)
    assert {e["key"]: e["size"] for e in stored["entries"]} == {_key("old.avi"): 500, _key("ours.avi"): 100}
    assert main._timelapse_baselines[_Printer.id] == {_key("old.avi"), _key("ours.avi")}
    assert _Printer.id not in main._untrusted_timelapse_baselines
    assert main._timelapse_baseline_owners[_Printer.id][3] == {_key("old.avi"): 500, _key("ours.avi"): 100}


@pytest.mark.asyncio
async def test_a_card_that_keeps_failing_ends_the_reread_with_the_boundary_still_unread():
    from backend.app import main

    keys = _unread()
    run = await _reread(keys, listings=[([], False)] * main._TIMELAPSE_BASELINE_REREAD_MAX_FAILED_ROUNDS)

    assert run.listed.await_count == main._TIMELAPSE_BASELINE_REREAD_MAX_FAILED_ROUNDS
    assert run.sleeps == [120.0, 240.0, 480.0, 960.0, 1800.0], "each failure doubles the wait, up to the cap"
    run.save.assert_not_called()
    assert _Printer.id in main._untrusted_timelapse_baselines
    assert main._timelapse_baselines[_Printer.id] is keys


@pytest.mark.asyncio
async def test_a_list_the_archive_refuses_never_reaches_memory():
    from backend.app import main

    keys = _unread()
    rounds = main._TIMELAPSE_BASELINE_REREAD_MAX_FAILED_ROUNDS
    await _reread(keys, listings=[([_v("ours.avi", 100)], True)] * rounds, saved=False)
    assert _Printer.id in main._untrusted_timelapse_baselines
    assert main._timelapse_baselines[_Printer.id] is keys


@pytest.mark.asyncio
async def test_a_disconnected_or_silent_printer_only_skips_a_round():
    from backend.app import main

    keys = _unread()
    run = await _reread(
        keys,
        listings=[([_v("old.avi", 1)], True)],
        states=[_state(connected=False), _state(timelapse=False), _state(), _state()],
    )
    assert run.listed.await_count == 1
    assert _Printer.id not in main._untrusted_timelapse_baselines


@pytest.mark.asyncio
async def test_the_reread_is_over_once_the_print_is():
    keys = _unread()
    run = await _reread(keys, listings=[], states=[_state(state="FINISH")])
    run.listed.assert_not_called()


@pytest.mark.asyncio
async def test_the_reread_is_over_once_the_boundary_was_taken():
    from backend.app import main

    keys = _unread()
    main._timelapse_baselines[_Printer.id] = {_key("next.avi")}  # the scan took it; a newer print has its own
    run = await _reread(keys, listings=[])
    run.listed.assert_not_called()


@pytest.mark.asyncio
async def test_a_run_that_lost_its_proof_while_the_card_was_read_keeps_nothing():
    from backend.app import main

    keys = _unread()
    proofs = iter([True, False])
    run = await _reread(keys, listings=[([_v("ours.avi", 1)], True)], may_run=lambda: next(proofs))
    run.save.assert_not_called()
    assert main._timelapse_baselines[_Printer.id] is keys


@pytest.mark.asyncio
async def test_shutdown_cancels_a_waiting_reread():
    import asyncio

    from backend.app import main

    keys = _unread()
    main._start_timelapse_baseline_reread(
        _Printer.id,
        keys,
        archive_id=1,
        archive_identity="ARCHIVE",
        epoch=queue_sources.current_epoch(),
        may_run=None,
    )
    task = main._timelapse_baseline_rereads[_Printer.id]
    await asyncio.sleep(0)
    await main.stop_timelapse_baseline_rereads()
    assert task.cancelled()
    assert not main._timelapse_baseline_rereads
