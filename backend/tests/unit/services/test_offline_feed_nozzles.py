"""The wake step does not switch on a printer whose known nozzle cannot print the file's side
(G01·П1 §12, upstream fe23f3eac).

What a switched-off printer has on its extruders is known while this process holds its client:
its feed snapshot keeps the diameters it last reported. A channel the file cut for one diameter,
on a side whose known nozzle is another, is a refusal routing would make once the printer is up,
so the printer is not woken for it. Everything the step cannot know wakes it as before: a side
or a diameter not heard, a printer heard by no client (a restart), a file whose mapping cannot
be read, and a rack (H2C, a direct rack), whose hotends are routing's question.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services.filament_requirements import PrintRequirements
from backend.app.services.offline_feed import OfflineFeed, OfflineSource, offline_nozzle_mismatch, read_offline_feed
from backend.app.services.printer_feed_snapshot import PrinterFeedSnapshot
from backend.app.services.printer_manager import printer_manager
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.unit.services.test_auto_queue_offline_feed_2876 import _Feeds, _item, _req

NOZZLE_MISMATCH = "Nozzle size or physical binding does not match."


def _h2d_file(left="0.4", right="0.6", *, status="ok"):
    """Slot 1 on the left (MQTT 1), slot 2 on the right (MQTT 0); the slicer's extruder 1 is the left."""
    return PrintRequirements(
        status=status,
        model="H2D",
        resolved_plate_id=1,
        nozzle_constraints={"nozzle_diameter": [left, right], "physical_extruder_map": ["1", "0"]},
        used_filaments=(
            {"slot_id": 1, "type": "PLA", "color": None, "tray_info_idx": None, "used_grams": 1.0, "nozzle_id": 1},
            {"slot_id": 2, "type": "PLA", "color": None, "tray_info_idx": None, "used_grams": 1.0, "nozzle_id": 0},
        ),
    )


def _single_file(diameter="0.4"):
    req = _req(("PLA", None))
    return PrintRequirements(
        status="ok",
        model="P1S",
        resolved_plate_id=1,
        nozzle_constraints={"nozzle_diameter": [diameter]},
        used_filaments=req.used_filaments,
    )


def _feed(nozzles, *, rack=False, sources=(("ams", "PLA", None),)):
    return OfflineFeed(
        sources=tuple(OfflineSource(k, m, c) for k, m, c in sources),
        ams_known=True,
        external_known=True,
        nozzle_diameters=nozzles,
        rack=rack,
    )


class TestTheMismatch:
    def test_a_known_other_diameter_on_the_files_side(self):
        assert offline_nozzle_mismatch(_h2d_file(), _feed({0: (0.4,), 1: (0.4,)})) == {
            "slot": 2,
            "nozzle": 0,
            "wanted": 0.6,
        }

    def test_the_diameters_the_file_was_cut_for(self):
        assert offline_nozzle_mismatch(_h2d_file(), _feed({0: (0.6,), 1: (0.4,)})) is None

    def test_a_side_not_heard_is_no_mismatch(self):
        assert offline_nozzle_mismatch(_h2d_file(), _feed({1: (0.4,)})) is None

    def test_a_printer_heard_by_no_client_is_no_mismatch(self):
        assert offline_nozzle_mismatch(_h2d_file(), OfflineFeed()) is None

    def test_a_rack_is_not_judged(self):
        assert offline_nozzle_mismatch(_single_file("0.6"), _feed({0: (0.4,)}, rack=True)) is None

    def test_a_file_whose_mapping_cannot_be_read(self):
        unread = PrintRequirements(status="unavailable", reason="nozzle_mapping_unavailable")
        assert offline_nozzle_mismatch(unread, _feed({0: (0.4,), 1: (0.4,)})) is None

    def test_a_file_naming_no_diameter(self):
        assert offline_nozzle_mismatch(_req(("PLA", None)), _feed({0: (0.6,)})) is None

    def test_a_side_the_files_map_does_not_name(self):
        req = _single_file("0.4")
        req = PrintRequirements(
            status="ok",
            model="P1S",
            resolved_plate_id=1,
            nozzle_constraints={"nozzle_diameter": ["0.4"], "physical_extruder_map": ["0"]},
            used_filaments=tuple({**s, "nozzle_id": 1} for s in req.used_filaments),
        )
        assert offline_nozzle_mismatch(req, _feed({0: (0.6,), 1: (0.6,)})) is None

    def test_a_single_nozzle_printer_is_judged_too(self):
        assert offline_nozzle_mismatch(_single_file("0.4"), _feed({0: (0.6,)})) == {
            "slot": 1,
            "nozzle": 0,
            "wanted": 0.4,
        }


def _snapshot(pid, model="H2D", nozzles=None):
    return PrinterFeedSnapshot(pid, model, False, 1, "", True, True, True, (), nozzles or {})


@pytest.mark.asyncio
class TestTheFeedReadsTheHeldClient:
    async def test_what_the_held_client_last_heard(self, db_session, printer_factory):
        printer = await printer_factory(name="H", model="H2D")
        with (
            patch.object(printer_manager, "get_feed_snapshot", lambda pid: _snapshot(pid, nozzles={0: (0.4,)})),
            patch.object(printer_manager, "last_tray_reading", lambda pid: {}),
        ):
            feed = await read_offline_feed(db_session, printer.id)
        assert feed.nozzle_diameters == {0: (0.4,)}
        assert feed.rack is False

    async def test_no_client_knows_no_nozzle(self, db_session, printer_factory):
        printer = await printer_factory(name="H", model="H2D")
        feed = await read_offline_feed(db_session, printer.id)
        assert feed.nozzle_diameters == {}

    async def test_an_h2c_is_a_rack(self, db_session, printer_factory):
        printer = await printer_factory(name="H", model="H2C")
        with (
            patch.object(printer_manager, "get_feed_snapshot", lambda pid: _snapshot(pid, "H2C", {0: (0.4,)})),
            patch.object(printer_manager, "last_tray_reading", lambda pid: {}),
        ):
            feed = await read_offline_feed(db_session, printer.id)
        assert feed.rack is True

    async def test_a_direct_rack_is_a_rack(self, db_session, printer_factory):
        printer = await printer_factory(name="H", model="H2D")
        direct = SimpleNamespace(model="H3C", direct_rack=True, nozzle_diameters={0: (0.4,)})
        with (
            patch.object(printer_manager, "get_feed_snapshot", lambda pid: direct),
            patch.object(printer_manager, "last_tray_reading", lambda pid: {}),
        ):
            feed = await read_offline_feed(db_session, printer.id)
        assert feed.rack is True

    async def test_unreadable_assignments_still_carry_the_nozzles(self, db_session, printer_factory):
        from backend.app.services import offline_feed

        printer = await printer_factory(name="H", model="H2D")
        with (
            patch.object(printer_manager, "get_feed_snapshot", lambda pid: _snapshot(pid, nozzles={0: (0.4,)})),
            patch.object(offline_feed, "_bound_internal", AsyncMock(side_effect=RuntimeError("down"))),
        ):
            feed = await read_offline_feed(db_session, printer.id)
        assert feed.nozzle_diameters == {0: (0.4,)}
        assert feed.sources == () and feed.ams_known is False


@pytest.mark.asyncio
class TestTheAutoQueueRefusesIt:
    async def _reason(self, feed, req, nozzles):
        from backend.app.services import auto_queue_eligibility as elig

        printers = [SimpleNamespace(id=1, name="P1", model="H2D")]
        with (
            patch.object(elig, "printers_for_item", AsyncMock(return_value=(printers, "H2D", ""))),
            patch.object(elig, "read_item_requirements", AsyncMock(return_value=req)),
            patch.object(elig.printer_manager, "get_feed_snapshot", lambda pid: _snapshot(pid, nozzles=nozzles)),
        ):
            return await elig.find_eligible_printer(
                None, _item(target_model="H2D"), set(), offline_feeds=_Feeds({1: feed})
            )

    async def test_a_known_mismatch_is_the_refusal(self):
        nozzles = {0: (0.4,), 1: (0.4,)}
        result = await self._reason(_feed(nozzles), _h2d_file(), nozzles)
        assert result.printer is None
        assert result.reason == f"P1: {NOZZLE_MISMATCH}"
        (fact,) = result.facts
        assert fact.code == "nozzle_mismatch"

    async def test_a_side_not_heard_stays_offline(self):
        result = await self._reason(_feed({1: (0.4,)}), _h2d_file(), {1: (0.4,)})
        assert "offline" in result.reason.lower()

    async def test_the_authors_scope_speaks_before_the_nozzle(self):
        from backend.app.services import auto_queue_eligibility as elig

        nozzles = {0: (0.4,), 1: (0.4,)}
        blocked = [{"slot": 1, "wanted": "PLA", "not_allowed": True}]
        with patch.object(elig, "offline_shortfall", lambda *a, **k: blocked):
            result = await self._reason(_feed(nozzles), _h2d_file(), nozzles)
        assert [f.code for f in result.facts] == ["printer_off_missing_filament"]


@pytest.mark.asyncio
class TestTheWakeStepPassesItOver:
    async def _wake(self, db_session, printer_factory, smart_plug_factory, feed, req):
        from backend.app.services import auto_queue_scheduler as aqs

        printer = await printer_factory(name="P1", model="H2D")
        await smart_plug_factory(name="plug", printer_id=printer.id, auto_on=True)
        turned_on: list[int] = []

        async def _service(plug, db):
            async def turn_on(p):
                turned_on.append(p.printer_id)
                return True

            return SimpleNamespace(turn_on=turn_on)

        sched = aqs.AutoQueueScheduler()
        sched._wake_cooldowns = {}
        with (
            patch.object(aqs, "offline_candidates_for", AsyncMock(return_value=[printer])),
            patch(
                "backend.app.services.smart_plug_manager.smart_plug_manager.get_service_for_plug",
                side_effect=_service,
            ),
        ):
            woke = await sched._wake_offline_printer(
                db_session, _item(target_model="H2D"), set(), requirements=req, offline_feeds=_Feeds({printer.id: feed})
            )
        return woke, turned_on

    async def test_a_known_mismatch_is_not_woken(self, db_session, printer_factory, smart_plug_factory):
        woke, turned_on = await self._wake(
            db_session, printer_factory, smart_plug_factory, _feed({0: (0.4,), 1: (0.4,)}), _h2d_file()
        )
        assert (woke, turned_on) == (False, [])

    async def test_an_unknown_nozzle_is_woken(self, db_session, printer_factory, smart_plug_factory):
        woke, turned_on = await self._wake(db_session, printer_factory, smart_plug_factory, _feed({}), _h2d_file())
        assert woke is True and len(turned_on) == 1


@pytest.fixture
def dispatcher(monkeypatch, test_engine):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from backend.app.services import print_scheduler as print_pass

    monkeypatch.setattr(print_pass, "async_session", async_sessionmaker(test_engine, expire_on_commit=False))
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    return scheduler


@pytest.mark.asyncio
@pytest.mark.integration
class TestThePrinterQueueDoesNotWakeIt:
    async def _pass(self, db_session, printer_factory, dispatcher, monkeypatch, feed):
        from backend.app.models.print_queue import PrintQueueItem
        from backend.app.services import filament_intake, print_scheduler as print_pass
        from backend.tests.integration.test_auto_queue_scheduler import (
            _make_printer_with_queue,
            _patch_printer_manager,
        )

        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="H2D")
        db_session.add(PrintQueueItem(queue_id=printer.id, position=1))
        await db_session.commit()

        class Feeds(_Feeds):
            def __init__(self):
                super().__init__({printer.id: feed})

        monkeypatch.setattr(print_pass, "OfflineFeedCache", Feeds)
        monkeypatch.setattr(filament_intake, "read_item_requirements", AsyncMock(return_value=_h2d_file()))
        monkeypatch.setattr(dispatcher, "_get_smart_plugs", AsyncMock(return_value=[]))
        monkeypatch.setattr(dispatcher, "_wake_plugs", lambda plugs: [SimpleNamespace(id=1)])
        wake = AsyncMock(return_value="booting")
        monkeypatch.setattr(dispatcher, "_begin_power_on", wake)
        monkeypatch.setattr(dispatcher, "_start_print", AsyncMock(return_value=True))
        elig, sched = _patch_printer_manager(set())  # nothing connected
        with elig, sched:
            await dispatcher.check_queue()
        return wake

    async def test_a_known_mismatch_is_not_woken(self, db_session, printer_factory, dispatcher, monkeypatch):
        wake = await self._pass(db_session, printer_factory, dispatcher, monkeypatch, _feed({0: (0.4,), 1: (0.4,)}))
        wake.assert_not_awaited()

    async def test_an_unknown_nozzle_is_woken(self, db_session, printer_factory, dispatcher, monkeypatch):
        wake = await self._pass(db_session, printer_factory, dispatcher, monkeypatch, _feed({}))
        wake.assert_awaited_once()

    async def test_a_calibration_row_is_not_judged(self, dispatcher, monkeypatch):
        from backend.app.services import filament_intake

        read = AsyncMock(return_value=_h2d_file())
        monkeypatch.setattr(filament_intake, "read_item_requirements", read)
        row = SimpleNamespace(id=1, is_calibration=True, calibration_session_id=7)
        mismatch = await dispatcher._offline_nozzle_mismatch(
            None, row, 1, _Feeds({1: _feed({0: (0.4,), 1: (0.4,)})}), None
        )
        assert mismatch is None
        read.assert_not_awaited()
