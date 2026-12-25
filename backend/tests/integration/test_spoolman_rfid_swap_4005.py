"""A Spoolman slot whose reel is swapped straight for an RFID one loses its old spool (upstream #4005).

A hand-assigned spool without a tag comes out and a reel with a tag goes in: the slot never
reads empty, so the slot row stayed, and a print fed from it was charged to a spool that is no
longer in the printer. Upstream drops the row of any slot whose tag no Spoolman spool has.

Ours asks the reel, not Spoolman: a row keeps the tag its slot read when it was bound (m328),
and goes when the slot reads another one -- known to Spoolman or not. So a spool a person gave to
a reel with an unknown tag, on purpose, stays; and a row nobody recorded a tag for adopts the
first reading instead of being judged by it. Never while a print is running or being charged: the
row is then the evidence of what the print used.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app import main as main_module
from backend.app.models.active_print_spoolman import ActivePrintSpoolman
from backend.app.models.archive import PrintArchive
from backend.app.models.settings import Settings
from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
from backend.app.services import spoolman_activity, spoolman_slot_tags
from backend.app.services.print_reconciliation import _reconcile_complete_archive
from backend.app.services.spoolman import SpoolmanClient

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

TAG_UID = "E47A6C1100000100"
TRAY_UUID = "2A3F92CB1A9E4EF3A1B2C3D4E5F60718"
OTHER_UUID = "9B1D92CB1A9E4EF3A1B2C3D4E5F60718"


def _tray(tray_uuid: str = "0" * 32, tag_uid: str = "0" * 16, **kwargs) -> dict:
    return {
        "id": 2,
        "tray_type": "PLA",
        "tray_sub_brands": "",
        "tray_color": "4D3324FF",
        "tray_info_idx": "GFA01",
        "tag_uid": tag_uid,
        "tray_uuid": tray_uuid,
        **kwargs,
    }


UNTAGGED = _tray()
TAGGED = _tray(TRAY_UUID, TAG_UID)
EMPTY = _tray(tray_type="", tray_color="")


def _status(tray: dict, state: str = "IDLE", **raw) -> SimpleNamespace:
    return SimpleNamespace(
        raw_data={"ams": [{"id": 0, "tray": [tray]}], **raw}, state=state, connected=True, layer_num=0, tray_now=255
    )


def _client(spools: list[dict], answer=None) -> SpoolmanClient:
    client = SpoolmanClient("http://spoolman.test")
    client.health_check = AsyncMock(return_value=True)
    client.get_spools = AsyncMock(return_value=spools)
    client.get_all_spools = AsyncMock(return_value=spools)
    client.get_spool = AsyncMock(side_effect=lambda number: {"id": number, "extra": {}, "filament": {}})
    client.sync_ams_tray = AsyncMock(return_value=answer)
    client.clear_location_for_removed_spools = AsyncMock(return_value=0)
    return client


HAND = {"id": 43, "extra": {}}
KNOWN = {"id": 7, "extra": {"tag": f'"{TRAY_UUID}"'}}


@pytest.fixture(autouse=True)
def nothing_waits():
    spoolman_slot_tags._waiting.clear()
    yield
    spoolman_slot_tags._waiting.clear()


@pytest.fixture
def main_db(monkeypatch, db_session):
    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    monkeypatch.setattr("backend.app.main.async_session", _session_ctx)
    monkeypatch.setattr("backend.app.core.database.async_session", _session_ctx)


@pytest.fixture
async def printer(db_session, printer_factory, main_db):
    db_session.add(Settings(key="spoolman_enabled", value="true"))
    db_session.add(Settings(key="spoolman_url", value="http://spoolman.test"))
    db_session.add(Settings(key="auto_add_unknown_rfid", value="false"))
    await db_session.commit()
    return await printer_factory()


async def _bind(db, printer, tray_tag: str | None, *, spool: int = 43, slot: tuple[int, int] = (0, 2)) -> None:
    db.add(
        SpoolmanSlotAssignment(
            printer_id=printer.id, ams_id=slot[0], tray_id=slot[1], spoolman_spool_id=spool, tray_tag=tray_tag
        )
    )
    await db.commit()


async def _rows(db) -> list[tuple[int, str | None]]:
    rows = await db.execute(
        select(SpoolmanSlotAssignment.spoolman_spool_id, SpoolmanSlotAssignment.tray_tag).order_by(
            SpoolmanSlotAssignment.id
        )
    )
    return [tuple(row) for row in rows.all()]


async def _spools(db) -> list[int]:
    return [number for number, _tag in await _rows(db)]


async def _pass(printer, tray: dict, client, state: str = "IDLE", **raw) -> list[dict]:
    status = _status(tray, state, **raw)
    main_module._unknown_tag_last_broadcast.pop(printer.id, None)
    with (
        patch("backend.app.services.ams_backup_compatibility_apply.rebuild_once", new=AsyncMock()),
        patch("backend.app.services.tag_preset.apply_spoolman_spool_preset", new=AsyncMock()),
        patch("backend.app.main.get_spoolman_client", AsyncMock(return_value=client)),
        patch.object(main_module.printer_manager, "get_status", return_value=status),
        patch.object(main_module.ws_manager, "send_printer_status", new=AsyncMock()),
        patch("backend.app.core.websocket.ws_manager.broadcast", new=AsyncMock()) as broadcast,
        patch.object(main_module.mqtt_relay, "on_ams_change", new=AsyncMock()),
    ):
        await main_module.on_ams_change(printer.id, status.raw_data["ams"])
    return [c.args[0] for c in broadcast.await_args_list]


def _announced(sent: list[dict]) -> list[tuple[int, int]]:
    return [(m["ams_id"], m["tray_id"]) for m in sent if m.get("type") == "spool_assignment_changed"]


class TestTheAutomaticPass:
    async def test_an_unknown_tag_takes_the_old_spool_out(self, db_session, printer):
        await _bind(db_session, printer, "")

        sent = await _pass(printer, TAGGED, _client([HAND]))

        assert await _rows(db_session) == []
        assert _announced(sent) == [(0, 2)]
        # And the "New filament detected" question comes, as before.
        assert [m["tray_uuid"] for m in sent if m.get("type") == "unknown_tag"] == [TRAY_UUID]

    async def test_a_tag_another_spool_has_takes_it_out_too(self, db_session, printer):
        """The pass writes no row of its own, so the old one would name the wrong reel in the usage journal."""
        await _bind(db_session, printer, "")

        await _pass(printer, TAGGED, _client([HAND, KNOWN], answer=KNOWN))

        assert await _rows(db_session) == []

    async def test_one_tagged_reel_for_another(self, db_session, printer):
        await _bind(db_session, printer, OTHER_UUID)

        await _pass(printer, TAGGED, _client([HAND]))

        assert await _rows(db_session) == []

    async def test_a_spool_given_to_this_very_reel_stays(self, db_session, printer):
        """Assigned on purpose to a slot that already read the tag, which no spool in Spoolman has."""
        await _bind(db_session, printer, spoolman_slot_tags.recorded(TAGGED))

        sent = await _pass(printer, TAGGED, _client([HAND]))

        assert await _spools(db_session) == [43]
        assert _announced(sent) == []

    async def test_the_other_side_of_the_same_reel_is_the_same_reel(self, db_session, printer):
        """A Bambu reel carries a chip on each side: another UID, the same tray UUID."""
        await _bind(db_session, printer, spoolman_slot_tags.recorded(_tray(TRAY_UUID, "0102030400000100")))

        await _pass(printer, TAGGED, _client([HAND]))

        assert await _spools(db_session) == [43]

    async def test_the_spools_own_tag_read_late_is_no_swap(self, db_session, printer):
        """Bound to a tray that read nothing; the tag it reads now is this spool's own."""
        await _bind(db_session, printer, "", spool=7)

        await _pass(printer, TAGGED, _client([KNOWN], answer=KNOWN))

        assert await _rows(db_session) == [(7, spoolman_slot_tags.recorded(TAGGED))]

    @pytest.mark.parametrize("tray_tag", ["", OTHER_UUID])
    async def test_a_tray_without_a_tag_keeps_the_spool(self, db_session, printer, tray_tag):
        await _bind(db_session, printer, tray_tag)

        await _pass(printer, UNTAGGED, _client([HAND], answer=HAND))

        assert await _rows(db_session) == [(43, tray_tag)]

    async def test_a_row_without_a_recorded_tag_adopts_the_reading(self, db_session, printer):
        """From before m328, or bound while the printer was away: judged from now on, not by this reading."""
        await _bind(db_session, printer, None)

        await _pass(printer, UNTAGGED, _client([HAND]))
        assert await _rows(db_session) == [(43, "")]

        await _pass(printer, TAGGED, _client([HAND]))
        assert await _rows(db_session) == []

    async def test_an_adopted_tag_is_kept(self, db_session, printer):
        await _bind(db_session, printer, None)

        await _pass(printer, TAGGED, _client([HAND]))
        await _pass(printer, TAGGED, _client([HAND]))

        assert await _rows(db_session) == [(43, spoolman_slot_tags.recorded(TAGGED))]

    async def test_an_empty_slot_says_nothing(self, db_session, printer):
        await _bind(db_session, printer, None)

        await _pass(printer, EMPTY, _client([HAND]))

        assert await _rows(db_session) == [(43, None)]

    async def test_auto_add_on_a_failed_create_changes_nothing_about_the_reel(self, db_session, printer):
        """Ours beside upstream, which keeps the row here: Spoolman refusing the new spool does not put the old
        one back into the slot."""
        setting = (
            await db_session.execute(select(Settings).where(Settings.key == "auto_add_unknown_rfid"))
        ).scalar_one()
        setting.value = "true"
        await db_session.commit()
        await _bind(db_session, printer, "")

        await _pass(printer, TAGGED, _client([HAND], answer=None))

        assert await _rows(db_session) == []

    async def test_an_external_input_is_asked_too(self, db_session, printer):
        """An H3C hotend's bypass inlet reads tags as well (upstream #3992)."""
        await _bind(db_session, printer, "", slot=(255, 3))

        sent = await _pass(printer, EMPTY, _client([HAND]), vt_tray=[{**TAGGED, "id": "248"}])

        assert await _rows(db_session) == []
        assert _announced(sent) == [(255, 3)]


class TestAPrintKeepsItsEvidence:
    @pytest.mark.parametrize("state", ["RUNNING", "PAUSE"])
    async def test_not_while_a_print_runs(self, db_session, printer, state):
        await _bind(db_session, printer, "")

        await _pass(printer, TAGGED, _client([HAND]), state=state)

        assert await _rows(db_session) == [(43, "")]

    async def test_not_while_the_print_is_being_charged(self, db_session, printer):
        await _bind(db_session, printer, "")
        db_session.add(
            PrintArchive(
                printer_id=printer.id, filename="a.3mf", file_path="", file_size=0, print_name="a", status="printing"
            )
        )
        await db_session.commit()

        await _pass(printer, TAGGED, _client([HAND]))

        assert await _rows(db_session) == [(43, "")]

    async def test_a_print_whose_end_nobody_saw_holds_nothing_afterwards(self, db_session, printer, archive_factory):
        """The reconcile closes such a print without its Spoolman tail, so its tracking row is left behind."""
        archive = await archive_factory(printer.id, status="printing", started_at=datetime(2026, 12, 25, 1, 0))
        db_session.add(
            ActivePrintSpoolman(printer_id=printer.id, archive_id=archive.id, filament_usage=[], ams_trays={})
        )
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]))
        assert await _rows(db_session) == [(43, "")]

        await _reconcile_complete_archive(db_session, archive, status="completed", uncertain=False)
        await _pass(printer, TAGGED, _client([HAND]))

        assert await _rows(db_session) == []

    async def test_the_close_of_such_a_print_judges_what_it_held(
        self, db_session, test_engine, printer, archive_factory, monkeypatch
    ):
        """With automatic sync off no pass comes after it."""
        # The judging runs beside the reconcile: a session of its own, as in the program.
        sessions = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
        monkeypatch.setattr("backend.app.core.database.async_session", sessions)
        archive = await archive_factory(printer.id, status="printing", started_at=datetime(2026, 12, 25, 1, 0))
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        with (
            patch("backend.app.services.spoolman.get_spoolman_client", AsyncMock(return_value=_client([HAND]))),
            patch("backend.app.services.printer_manager.printer_manager.get_status", return_value=_status(TAGGED)),
            patch("backend.app.core.websocket.ws_manager.broadcast", new=AsyncMock()),
        ):
            await _reconcile_complete_archive(db_session, archive, status="completed", uncertain=False)
            for task in list(spoolman_slot_tags.running()):
                await task

        assert await _rows(db_session) == []

    async def test_nothing_is_adopted_from_a_running_print(self, db_session, printer):
        await _bind(db_session, printer, None)

        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        assert await _rows(db_session) == [(43, None)]

    async def test_the_swap_is_settled_when_the_print_is_over(self, db_session, printer):
        """The AMS says nothing new at the end of a print, and the next one would freeze the old spool."""
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        client = _client([HAND])
        sent = await _print_over(printer, _status(TAGGED), client, times=2)

        assert await _rows(db_session) == []
        assert _announced(sent) == [(0, 2)]
        client.get_spools.assert_awaited_once()  # the second end of a print finds nothing waiting

    async def test_the_same_reel_stays_when_the_print_is_over(self, db_session, printer):
        """The spool's own tag, read during the print."""
        await _bind(db_session, printer, "", spool=7)
        await _pass(printer, TAGGED, _client([]), state="RUNNING")

        await _print_over(printer, _status(TAGGED), _client([KNOWN]))

        assert await _rows(db_session) == [(7, spoolman_slot_tags.recorded(TAGGED))]

    @pytest.mark.parametrize("failure", ["no answer", "no answer about the spool", "away"])
    async def test_what_could_not_be_judged_waits_for_the_next_print(self, db_session, printer, failure):
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        client, status = _client([HAND]), _status(TAGGED)
        if failure == "no answer":
            client.get_spools = AsyncMock(side_effect=ConnectionError("Spoolman is down"))
        elif failure == "no answer about the spool":  # an archived one is not in the list
            client = _client([])
            client.get_spool = AsyncMock(side_effect=ConnectionError("Spoolman is down"))
        else:
            status.connected = False
        await _print_over(printer, status, client)
        assert await _rows(db_session) == [(43, "")]

        await _print_over(printer, _status(TAGGED), _client([HAND]))
        assert await _rows(db_session) == []

    async def test_another_printers_accounting_puts_it_off_only_until_that_ends(self, db_session, printer):
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        async def another_print_ends():
            spoolman_activity.enter_window()
            return [HAND]

        client = _client([HAND])
        client.get_spools = AsyncMock(side_effect=another_print_ends)
        try:
            await _print_over(printer, _status(TAGGED), client)
            assert await _rows(db_session) == [(43, "")]
        finally:
            spoolman_activity.leave_window()

        await _print_over(SimpleNamespace(id=printer.id + 1), _status(TAGGED), _client([HAND]))
        assert await _rows(db_session) == []

    async def test_accounting_that_ends_right_after_the_check_is_not_missed(self, db_session, printer, monkeypatch):
        """Found held, the rows are put on the list before anything else runs: that end is then the one they wait for."""
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")
        spoolman_slot_tags._waiting.clear()
        waiting = []
        commit = db_session.commit

        async def committed():
            waiting.append(printer.id in spoolman_slot_tags._waiting)
            await commit()

        monkeypatch.setattr(db_session, "commit", committed)
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        assert waiting[-1] is True

    async def test_a_printer_still_printing_is_not_asked_of_spoolman(self, db_session, printer):
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        client = _client([HAND])
        await _print_over(SimpleNamespace(id=printer.id + 1), _status(TAGGED, "RUNNING"), client)

        assert await _rows(db_session) == [(43, "")]
        client.get_spools.assert_not_awaited()
        await _print_over(printer, _status(TAGGED), _client([HAND]))
        assert await _rows(db_session) == []

    @pytest.mark.parametrize("reading", ["empty", "no tag", "nothing yet"])
    async def test_what_the_slot_reads_during_the_print_does_not_end_the_wait(self, db_session, printer, reading):
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        now = _status({"empty": EMPTY, "no tag": UNTAGGED}.get(reading, TAGGED), "RUNNING")
        if reading == "nothing yet":  # just reconnected
            now.raw_data = {}
        await _print_over(SimpleNamespace(id=printer.id + 1), now, _client([HAND]))
        await _print_over(printer, _status(TAGGED), _client([HAND]))

        assert await _rows(db_session) == []

    async def test_a_printer_that_reports_no_slots_yet_is_asked_later(self, db_session, printer):
        await _bind(db_session, printer, "")
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        now = _status(TAGGED)
        now.raw_data = {}
        await _print_over(printer, now, _client([HAND]))
        await _print_over(printer, _status(TAGGED), _client([HAND]))

        assert await _rows(db_session) == []

    async def test_a_print_without_a_swap_asks_nothing(self, db_session, printer):
        await _bind(db_session, printer, spoolman_slot_tags.recorded(TAGGED))
        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")

        assert not spoolman_slot_tags._waiting


async def _print_over(printer, status, client, times: int = 1) -> list[dict]:
    with (
        patch("backend.app.main._on_print_complete_windowed", AsyncMock()),
        patch("backend.app.services.spoolman.get_spoolman_client", AsyncMock(return_value=client)),
        patch("backend.app.services.printer_manager.printer_manager.get_status", return_value=status),
        patch("backend.app.core.websocket.ws_manager.broadcast", new=AsyncMock()) as broadcast,
    ):
        for _ in range(times):
            await main_module.on_print_complete(printer.id, {})
        for task in list(spoolman_slot_tags.running()):
            await task
    return [c.args[0] for c in broadcast.await_args_list]


PATHS = ["/api/v1/spoolman/sync/{id}", "/api/v1/spoolman/sync-all"]


async def _sync(async_client, printer, path: str, tray: dict, client, state: str = "IDLE", **raw) -> list[dict]:
    with (
        patch("backend.app.api.routes.spoolman.get_spoolman_client", AsyncMock(return_value=client)),
        patch("backend.app.api.routes.spoolman.printer_manager") as pm,
        patch("backend.app.core.websocket.ws_manager.broadcast", new_callable=AsyncMock) as broadcast,
    ):
        pm.get_status = MagicMock(return_value=_status(tray, state, **raw))
        response = await async_client.post(path.format(id=printer.id))
    assert response.status_code == 200, response.text
    return [c.args[0] for c in broadcast.await_args_list]


@pytest.mark.parametrize("path", PATHS)
class TestTheSyncButtons:
    async def test_they_take_the_old_spool_out_too(self, async_client, db_session, printer, path):
        await _bind(db_session, printer, "")

        sent = await _sync(async_client, printer, path, TAGGED, _client([HAND]))

        assert await _rows(db_session) == []
        assert _announced(sent) == [(0, 2)]

    async def test_not_mid_print(self, async_client, db_session, printer, path):
        await _bind(db_session, printer, "")

        await _sync(async_client, printer, path, TAGGED, _client([HAND]), state="RUNNING")

        assert await _spools(db_session) == [43]

    async def test_a_sync_mid_print_is_finished_after_it_without_automatic_sync(
        self, async_client, db_session, printer, path
    ):
        """The automatic pass does nothing in this mode, so the Sync itself is taken up after the print."""
        db_session.add(Settings(key="spoolman_sync_mode", value="manual"))
        await _bind(db_session, printer, "")
        await _bind(db_session, printer, TRAY_UUID, spool=44, slot=(255, 3))
        blank = {"id": "248", "tray_type": "", "tag_uid": "0" * 16, "tray_uuid": "0" * 32}

        await _sync(async_client, printer, path, TAGGED, _client([HAND]), state="RUNNING", vt_tray=[blank])
        assert await _spools(db_session) == [43, 44]

        await _print_over(printer, _status(TAGGED, vt_tray=[blank]), _client([HAND]))
        assert await _spools(db_session) == []

    async def test_an_input_that_empties_after_the_sync_keeps_its_spool(self, async_client, db_session, printer, path):
        """The Sync asked about the inputs as they were: one it found loaded proves nothing by emptying later."""
        db_session.add(Settings(key="spoolman_sync_mode", value="manual"))
        await _bind(db_session, printer, "")
        await _bind(db_session, printer, OTHER_UUID, spool=44, slot=(255, 3))
        loaded = {**_tray(OTHER_UUID), "id": "248"}
        blank = {"id": "248", "tray_type": "", "tag_uid": "0" * 16, "tray_uuid": "0" * 32}

        await _sync(async_client, printer, path, TAGGED, _client([HAND]), state="RUNNING", vt_tray=[loaded])
        await _print_over(printer, _status(TAGGED, vt_tray=[blank]), _client([HAND]))

        assert await _spools(db_session) == [44]

    async def test_a_swap_nobody_asked_about_stays_without_automatic_sync(
        self, async_client, db_session, printer, path
    ):
        db_session.add(Settings(key="spoolman_sync_mode", value="manual"))
        await _bind(db_session, printer, "")

        await _pass(printer, TAGGED, _client([HAND]), state="RUNNING")
        await _print_over(printer, _status(TAGGED), _client([HAND]))

        assert await _spools(db_session) == [43]

    async def test_a_spool_given_to_this_very_reel_stays(self, async_client, db_session, printer, path):
        await _bind(db_session, printer, spoolman_slot_tags.recorded(TAGGED))

        await _sync(async_client, printer, path, TAGGED, _client([HAND]))

        assert await _spools(db_session) == [43]

    async def test_the_spool_found_by_the_tag_is_bound_with_it(self, async_client, db_session, printer, path):
        """Repointed (a row was there) or inserted: either way the row remembers the reel it was made for."""
        await _bind(db_session, printer, "")
        client = _client([HAND, KNOWN], answer={"id": 7, "extra": {}})  # an answer that carries no tag yet

        await _sync(async_client, printer, path, TAGGED, client)
        assert await _rows(db_session) == [(7, spoolman_slot_tags.recorded(TAGGED))]

        await db_session.execute(SpoolmanSlotAssignment.__table__.delete())
        await db_session.commit()
        await _sync(async_client, printer, path, TAGGED, client)
        assert await _rows(db_session) == [(7, spoolman_slot_tags.recorded(TAGGED))]

    async def test_a_tagged_spool_taken_off_an_external_input_leaves_it(self, async_client, db_session, printer, path):
        """An input has no presence bit; one that read a tag and now holds nothing has said enough."""
        await _bind(db_session, printer, TRAY_UUID, slot=(255, 3))
        blank = {"id": "248", "tray_type": "", "tag_uid": "0" * 16, "tray_uuid": "0" * 32}

        await _sync(async_client, printer, path, UNTAGGED, _client([HAND]), vt_tray=[blank])

        assert await _rows(db_session) == []

    @pytest.mark.parametrize("tray_tag", [None, ""])
    async def test_an_external_spool_without_a_tag_does_not(self, async_client, db_session, printer, path, tray_tag):
        await _bind(db_session, printer, tray_tag, slot=(255, 0))

        await _sync(async_client, printer, path, UNTAGGED, _client([HAND]), vt_tray=[{"id": "254", "tray_type": ""}])

        assert await _rows(db_session) == [(43, tray_tag)]


class TestTheDoorsRecordTheReel:
    """What the slot read when the spool was given to it."""

    async def _assign(self, async_client, printer, status) -> None:
        client = _client([HAND])
        base = "backend.app.services.printer_manager.printer_manager"
        with (
            patch("backend.app.api.routes.spoolman_inventory._get_client", AsyncMock(return_value=client)),
            patch(f"{base}.get_status", return_value=status),
            patch(f"{base}.get_client", return_value=None),
        ):
            response = await async_client.post(
                "/api/v1/spoolman/inventory/slot-assignments",
                json={"printer_id": printer.id, "ams_id": 0, "tray_id": 2, "spoolman_spool_id": 43},
            )
        assert response.status_code == 200, response.text

    @pytest.mark.parametrize(
        ("status", "tray_tag"),
        [
            (_status(TAGGED), spoolman_slot_tags.recorded(TAGGED)),
            (_status(UNTAGGED), ""),
            (_status(EMPTY), None),
            (SimpleNamespace(**{**vars(_status(TAGGED)), "connected": False}), None),
        ],
        ids=["the tag", "no tag", "nothing in the slot", "an old report"],
    )
    async def test_a_hand_assignment(self, async_client, db_session, printer, status, tray_tag):
        await self._assign(async_client, printer, status)

        assert await _rows(db_session) == [(43, tray_tag)]

    async def test_a_new_assignment_forgets_the_reel_before(self, async_client, db_session, printer):
        await _bind(db_session, printer, OTHER_UUID, spool=9)

        await self._assign(async_client, printer, _status(EMPTY))

        assert await _rows(db_session) == [(43, None)]

    async def test_adding_the_spool_from_the_slot(self, async_client, db_session, printer):
        with (
            patch(
                "backend.app.api.routes.spoolman.get_spoolman_client",
                AsyncMock(return_value=_client([], answer={"id": 11, "extra": {}})),
            ),
            patch("backend.app.api.routes.spoolman.printer_manager") as pm,
        ):
            pm.get_status.return_value = _status(TAGGED)
            response = await async_client.post(
                "/api/v1/spoolman/spools/from-slot", json={"printer_id": printer.id, "ams_id": 0, "tray_id": 2}
            )

        assert response.status_code == 200, response.text
        assert await _rows(db_session) == [(11, spoolman_slot_tags.recorded(TAGGED))]


class TestWhatARowKeeps:
    async def test_the_reading(self):
        assert spoolman_slot_tags.recorded(None) is None
        assert spoolman_slot_tags.recorded(EMPTY) is None
        # A tag left on a tray that holds nothing is no reel.
        assert spoolman_slot_tags.recorded({**TAGGED, "tray_type": ""}) is None
        assert spoolman_slot_tags.recorded(UNTAGGED) == ""
        assert set(spoolman_slot_tags.recorded(TAGGED).split(",")) == {TRAY_UUID, TAG_UID, TAG_UID[:8]}

    async def test_it_fits_the_column(self):
        longest = spoolman_slot_tags.recorded(_tray("F" * 32, "E" * 16))
        assert len(longest) <= SpoolmanSlotAssignment.__table__.c.tray_tag.type.length

    async def test_every_form_of_the_report(self):
        units = [{"id": "0", "tray": [TAGGED]}, {"id": 128, "tray": [{**UNTAGGED, "id": "0"}]}, "junk"]
        expected = {(0, 2): spoolman_slot_tags.recorded(TAGGED), (128, 0): ""}
        assert spoolman_slot_tags.seen({"ams": units}) == expected
        assert spoolman_slot_tags.seen({"ams": {"ams": units}}) == expected
        assert spoolman_slot_tags.seen({"ams": {"tray": [TAGGED]}}) == {(0, 2): spoolman_slot_tags.recorded(TAGGED)}
        assert spoolman_slot_tags.seen(None) == {}
