"""A Spoolman slot assigned while its printer is offline is configured once it is back (upstream #3771).

The built-in inventory has replayed a slot's configuration on the first AMS report that
shows it loaded; the Spoolman ledger had nothing like it, so an assign the printer never
got stayed unconfigured. The row is now marked ``pending_config`` (m303) -- before the
publish, as the printer looks then, so a process that dies in between keeps it -- the
replay (``services/spoolman_pending_config``) sends it once the slot is loaded, judging the
spool as every confirming reader does (m266), and any writer that puts another spool in the
slot ends it.
"""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text, update

from backend.app.models.settings import Settings
from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
from backend.app.services import spoolman_slot_ledger
from backend.app.services.spoolman import SpoolmanNotFoundError, SpoolmanUnavailableError

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

STAMP = "2026-09-01T10:00:00Z"
TAG = "A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4"
LOADED = {"id": 0, "tray_type": "PLA", "tray_color": "FF0000FF", "state": 11, "tag_uid": "", "tray_uuid": ""}


def _spool(number: int = 10, *, registered: str | None = STAMP, **extra) -> dict:
    return {
        "id": number,
        "remaining_weight": 800.0,
        "used_weight": 200.0,
        "registered": registered,
        "archived": False,
        "filament": {
            "id": 5,
            "name": "PLA Basic",
            "material": "PLA",
            "color_hex": "FF0000",
            "weight": 1000,
            "spool_weight": 250,
            "vendor": {"id": 1, "name": "Bambu Lab"},
        },
        "extra": extra,
    }


async def _row(db_session, printer_id) -> SpoolmanSlotAssignment | None:
    return (
        await db_session.execute(
            select(SpoolmanSlotAssignment)
            .where(SpoolmanSlotAssignment.printer_id == printer_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _seed(db_session, printer_id, number: int = 10, *, stamp: str | None = STAMP, pending: bool = True):
    db_session.add(
        SpoolmanSlotAssignment(
            printer_id=printer_id,
            ams_id=0,
            tray_id=0,
            spoolman_spool_id=number,
            spool_registered=stamp,
            pending_config=pending,
        )
    )
    await db_session.commit()


def _spoolman(spool: dict) -> MagicMock:
    client = MagicMock()
    client.get_spool = AsyncMock(return_value=spool)
    client.get_spools = AsyncMock(return_value=[])
    return client


async def _assign(async_client, printer_id, number: int, *, mqtt, apply=None):
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "backend.app.api.routes.spoolman_inventory._get_client",
                new=AsyncMock(return_value=_spoolman(_spool(number))),
            )
        )
        pm = stack.enter_context(patch("backend.app.api.routes.spoolman_inventory.printer_manager"))
        if apply is not None:
            stack.enter_context(patch("backend.app.api.routes.spoolman_inventory.apply_spoolman_spool_to_slot", apply))
        pm.get_client.return_value = mqtt
        pm.get_status.return_value = None
        pm.get_model.return_value = "P1S"
        response = await async_client.post(
            "/api/v1/spoolman/inventory/slot-assignments",
            json={"spoolman_spool_id": number, "printer_id": printer_id, "ams_id": 0, "tray_id": 0},
        )
    assert response.status_code == 200, response.text
    return response.json()


def _mqtt(*, connected: bool = True, publishes: bool = True) -> MagicMock:
    client = MagicMock()
    client.state.connected = connected
    client.ams_set_filament_setting.return_value = publishes
    return client


class TestTheAssign:
    @pytest.mark.parametrize("publishes", [False, True], ids=["refused", "sent"])
    async def test_it_marks_what_did_not_reach_the_printer(
        self, async_client: AsyncClient, db_session, printer_factory, publishes
    ):
        printer = await printer_factory()

        body = await _assign(async_client, printer.id, 10, mqtt=_mqtt(publishes=publishes))

        assert body["id"] == 10  # still the spool
        assert (body["configured"], body["pending_config"], body["printer_offline"]) == (
            publishes,
            not publishes,
            not publishes,
        )
        assert (await _row(db_session, printer.id)).pending_config is (not publishes)

    async def test_a_printer_without_a_client_is_pending(self, async_client: AsyncClient, db_session, printer_factory):
        printer = await printer_factory()

        body = await _assign(async_client, printer.id, 10, mqtt=None)

        assert (body["configured"], body["printer_offline"]) == (False, True)
        assert (await _row(db_session, printer.id)).pending_config is True

    async def test_the_row_is_pending_before_the_publish(self, async_client: AsyncClient, db_session, printer_factory):
        """A process that dies between the commit and the publish keeps the slot pending."""
        from backend.app.core import database

        printer = await printer_factory()
        seen = []

        async def apply(db, **kwargs):
            async with database.async_session() as probe:
                seen.append(
                    (
                        await probe.execute(
                            select(SpoolmanSlotAssignment.pending_config).where(
                                SpoolmanSlotAssignment.printer_id == printer.id
                            )
                        )
                    ).scalar_one()
                )
            return False

        await _assign(async_client, printer.id, 10, mqtt=_mqtt(connected=False), apply=apply)

        assert seen == [True]

    async def test_a_printer_that_connected_meanwhile_is_not_pending(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        printer = await printer_factory()

        # Not connected when the row is written, back for the publish.
        body = await _assign(async_client, printer.id, 10, mqtt=_mqtt(connected=False, publishes=True))

        assert body["printer_offline"] is False
        assert (await _row(db_session, printer.id)).pending_config is False

    @pytest.mark.parametrize("number", [10, 11], ids=["same-spool", "another-spool"])
    async def test_an_online_assign_ends_the_pending_one(
        self, async_client: AsyncClient, db_session, printer_factory, number
    ):
        printer = await printer_factory()
        await _seed(db_session, printer.id, 10)

        await _assign(async_client, printer.id, number, mqtt=_mqtt())

        row = await _row(db_session, printer.id)
        assert (row.spoolman_spool_id, row.pending_config) == (number, False)

    async def test_the_outcome_is_written_only_for_the_spool_it_was_for(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        """Another writer gives the slot another spool meanwhile: that row keeps its own state."""
        from backend.app.core import database

        printer = await printer_factory()

        async def apply(db, **kwargs):
            async with database.async_session() as other:
                await other.execute(
                    update(SpoolmanSlotAssignment)
                    .where(SpoolmanSlotAssignment.printer_id == printer.id)
                    .values(spoolman_spool_id=99, pending_config=False)
                )
                await other.commit()
            return False  # refused: this assign would mark its spool pending

        await _assign(async_client, printer.id, 10, mqtt=_mqtt(), apply=apply)

        row = await _row(db_session, printer.id)
        assert (row.spoolman_spool_id, row.pending_config) == (99, False)


class TestTheLink:
    """``link_spool`` with a slot writes the slot through the same body and the same marker."""

    @pytest.mark.parametrize("publishes", [False, True], ids=["refused", "sent"])
    async def test_a_link_that_did_not_reach_the_printer_is_pending(self, db_session, publishes):
        from backend.tests.unit.routes.test_spoolman_slot_publish_rules import (
            live_tray,
            make_printer,
            run_route,
            spoolman_spool,
        )

        printer = await make_printer(db_session, f"01P00A00003771{int(publishes)}")
        from backend.app.services import slot_assignment_publish

        with patch.object(slot_assignment_publish, "publish_slot_plan", return_value=publishes):
            await run_route(db_session, "link", printer, raw_spool=spoolman_spool(), tray=live_tray())

        row = (
            await db_session.execute(
                select(SpoolmanSlotAssignment)
                .where(SpoolmanSlotAssignment.printer_id == printer.id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        assert row.pending_config is (not publishes)


class TestTheSharedUpsert:
    """Every other writer of the ledger: the marker stays only for the same spool."""

    @pytest.mark.parametrize(
        ("number", "stored", "written", "kept"),
        [
            (10, STAMP, STAMP, True),
            (10, None, STAMP, True),  # an unstamped row takes its first stamp
            (10, STAMP, None, True),  # a writer that read no stamp refutes nothing
            (10, STAMP, "2026-10-01T10:00:00Z", False),  # the number names another spool
            (11, STAMP, STAMP, False),
        ],
        ids=["same", "first-stamp", "no-stamp-read", "other-stamp", "other-number"],
    )
    async def test_the_marker_follows_the_spool(self, db_session, printer_factory, number, stored, written, kept):
        printer = await printer_factory()
        await _seed(db_session, printer.id, 10, stamp=stored)

        await db_session.execute(
            text(spoolman_slot_ledger.UPSERT_SLOT),
            {
                "printer_id": printer.id,
                "ams_id": 0,
                "tray_id": 0,
                "spool_id": number,
                "stamp": written,
                "tray_tag": None,
            },
        )
        await db_session.commit()

        assert (await _row(db_session, printer.id)).pending_config is kept

    async def test_the_sync_repointing_a_slot_ends_it(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id, 10)
        change = spoolman_slot_ledger.SyncChange(ams_id=0, tray_id=0, spool_id=12, stamp=STAMP, by_tag=True)

        with patch("backend.app.services.spool_single_slot.announce", AsyncMock()):
            await spoolman_slot_ledger.write_sync_results(
                db_session, printer_id=printer.id, read={(0, 0): 10}, changes=[change], empties=[]
            )

        row = await _row(db_session, printer.id)
        assert (row.spoolman_spool_id, row.pending_config) == (12, False)

    async def test_a_new_row_is_not_pending(self, db_session, printer_factory):
        printer = await printer_factory()
        change = spoolman_slot_ledger.SyncChange(ams_id=0, tray_id=0, spool_id=12, stamp=STAMP, by_tag=True)

        with patch("backend.app.services.spool_single_slot.announce", AsyncMock()):
            await spoolman_slot_ledger.write_sync_results(
                db_session, printer_id=printer.id, read={}, changes=[change], empties=[]
            )

        assert (await _row(db_session, printer.id)).pending_config is False


class TestTheReplay:
    async def _replay(
        self,
        db_session,
        printer_id,
        *,
        apply=None,
        spool=None,
        get_spool=None,
        connected=True,
        tray=LOADED,
        feeds_print=False,
        spoolman_on=True,
        evidence_held=False,
    ):
        from backend.app.services import spoolman_pending_config

        if spoolman_on:
            db_session.add(Settings(key="spoolman_enabled", value="true"))
            db_session.add(Settings(key="spoolman_url", value="http://localhost:7912"))
            await db_session.commit()
        spoolman = MagicMock()
        spoolman.get_spool = get_spool or AsyncMock(return_value=spool if spool is not None else _spool())
        status = SimpleNamespace(connected=connected, raw_data={}, state="RUNNING" if feeds_print else "IDLE")
        apply = apply if apply is not None else AsyncMock(return_value=True)
        with (
            patch("backend.app.services.printer_manager.printer_manager") as pm,
            patch("backend.app.main._slot_feeds_print", return_value=feeds_print),
            patch.object(spoolman_pending_config, "configured_client", AsyncMock(return_value=spoolman)),
            patch("backend.app.api.routes.spoolman_inventory.apply_spoolman_spool_to_slot", apply),
            patch("backend.app.services.spoolman_spool_identity.evidence_held", AsyncMock(return_value=evidence_held)),
            patch("backend.app.services.spool_single_slot.announce", AsyncMock()),
        ):
            pm.get_status.return_value = status
            await spoolman_pending_config.replay(printer_id, [{"id": 0, "tray": [tray]}], printing_now=feeds_print)
        return await _row(db_session, printer_id), apply

    async def test_a_loaded_slot_is_configured(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, apply = await self._replay(db_session, printer.id)

        apply.assert_awaited_once()
        assert apply.await_args.kwargs["spoolman_spool_id"] == 10
        assert apply.await_args.kwargs["spool_registered"] == STAMP
        assert apply.await_args.kwargs["mapped"]["material"] == "PLA"
        assert row.pending_config is False

    async def test_still_not_sent_stays_pending(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, _ = await self._replay(db_session, printer.id, apply=AsyncMock(return_value=False))

        assert row.pending_config is True

    async def test_an_attempt_that_raised_ends_it(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, _ = await self._replay(db_session, printer.id, apply=AsyncMock(side_effect=RuntimeError("boom")))

        assert row.pending_config is False

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"connected": False},
            {"tray": {"id": 0, "tray_type": "", "tray_color": "", "state": 9}},
            {"feeds_print": True},
            {"spoolman_on": False},
            {"get_spool": AsyncMock(side_effect=SpoolmanUnavailableError("down"))},
        ],
        ids=["offline", "empty-slot", "feeding-the-print", "built-in-mode", "spoolman-not-answering"],
    )
    async def test_nothing_is_sent_and_it_stays_pending(self, db_session, printer_factory, kwargs):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, apply = await self._replay(db_session, printer.id, **kwargs)

        apply.assert_not_awaited()
        assert row.pending_config is True

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"get_spool": AsyncMock(side_effect=SpoolmanNotFoundError("no such spool"))},
            {"spool": _spool(registered="2026-10-01T10:00:00Z")},
        ],
        ids=["gone", "another-spool-under-the-number"],
    )
    async def test_a_refuted_binding_is_removed_and_nothing_sent(self, db_session, printer_factory, kwargs):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, apply = await self._replay(db_session, printer.id, **kwargs)

        apply.assert_not_awaited()
        assert row is None

    async def test_a_refuted_binding_that_is_a_prints_evidence_stays_not_pending(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, apply = await self._replay(
            db_session,
            printer.id,
            get_spool=AsyncMock(side_effect=SpoolmanNotFoundError("no such spool")),
            evidence_held=True,
        )

        apply.assert_not_awaited()
        assert (row.spoolman_spool_id, row.pending_config) == (10, False)

    async def test_another_printers_row_of_the_number_is_left_to_its_own_reader(self, db_session, printer_factory):
        printer = await printer_factory()
        other = await printer_factory()
        await _seed(db_session, printer.id)
        db_session.add(
            SpoolmanSlotAssignment(
                printer_id=other.id, ams_id=0, tray_id=1, spoolman_spool_id=10, spool_registered=STAMP
            )
        )
        await db_session.commit()

        await self._replay(db_session, printer.id, get_spool=AsyncMock(side_effect=SpoolmanNotFoundError("gone")))

        assert await _row(db_session, printer.id) is None
        assert (await _row(db_session, other.id)).spoolman_spool_id == 10

    async def test_a_row_from_before_the_stamps_adopts_the_spool_and_sends(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id, stamp=None)

        row, apply = await self._replay(db_session, printer.id)

        apply.assert_awaited_once()
        assert (row.spool_registered, row.pending_config) == (STAMP, False)

    async def test_an_archived_spool_ends_it_and_sends_nothing(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)
        spool = _spool()
        spool["archived"] = True

        row, apply = await self._replay(db_session, printer.id, spool=spool)

        apply.assert_not_awaited()
        assert row.pending_config is False

    async def test_another_reels_tag_ends_it_and_sends_nothing(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, apply = await self._replay(db_session, printer.id, tray={**LOADED, "tray_uuid": TAG})

        apply.assert_not_awaited()
        assert row.pending_config is False

    async def test_the_spools_own_tag_is_configured(self, db_session, printer_factory):
        printer = await printer_factory()
        await _seed(db_session, printer.id)

        row, apply = await self._replay(
            db_session, printer.id, spool=_spool(tag=f'"{TAG}"'), tray={**LOADED, "tray_uuid": TAG}
        )

        apply.assert_awaited_once()
        assert row.pending_config is False


async def test_every_ams_change_runs_the_replay(db_session, printer_factory):
    """``_on_ams_change`` asks for the replay on every report, the printer's lock held by its caller."""
    from backend.app import main

    printer = await printer_factory()
    ams_data = [{"id": 0, "tray": [LOADED]}]
    replay = AsyncMock()

    with (
        patch("backend.app.services.spoolman_pending_config.replay", replay),
        patch.object(main, "printer_manager") as pm,
    ):
        pm.get_status.return_value = SimpleNamespace(state="IDLE", raw_data={}, connected=True)
        await main._on_ams_change(printer.id, ams_data, built_in_owned=False)

    replay.assert_awaited_once()
    assert replay.await_args.args[:2] == (printer.id, ams_data)
    assert replay.await_args.kwargs == {"printing_now": False}
