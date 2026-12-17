"""Integration tests for AutoQueueScheduler.

Exercises the full assign flow against an in-memory DB with mocked
printer_manager state — covers:

- Successful assignment when a printer is idle, model matches, and
  filament types are loaded.
- waiting_reason populated when no eligible printer is available.
- busy_printers honoured (printer marked printing in PrinterQueue).
- Batch fan-out: 4 items, 2 idle printers → 2 assigned, 2 wait.
- SJF + been_jumped guard marks longer pending peers.
- ``manual_start=True`` items skipped.
- ``scheduled_time`` in future skipped.

The full per-printer dispatch (FTP / MQTT) is NOT tested here — these
tests only verify the auto-queue → print_queue handoff.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.services.auto_queue_eligibility import find_eligible_printer
from backend.app.services.auto_queue_scheduler import AutoQueueScheduler
from backend.app.services.farm_forecast import model_key
from backend.app.services.printer_feed_snapshot import FeedTelemetry, snapshot_from_state
from backend.tests.fixtures.filament_routing_cases import DUAL_SETTINGS, mixed_filaments, write_routing_3mf
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401

_test_models = {}


@pytest.fixture
def routing_item(tmp_path):
    """Scheduler scenarios carry readable source evidence, as real intake now guarantees."""
    count = 0

    def make(**kwargs):
        nonlocal count
        count += 1
        path = write_routing_3mf(
            tmp_path / f"item-{count}.3mf",
            {
                1: [
                    {"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"},
                ]
            },
            model=kwargs.get("target_model", "A1MINI"),
        )
        return AutoQueueItem(
            library_file=LibraryFile(
                filename=path.name, file_path=str(path), file_type="gcode", file_size=path.stat().st_size
            ),
            **kwargs,
        )

    return make


def _idle_status(filament_types: list[str], colors: list[str] | None = None) -> SimpleNamespace:
    """Build a printer status with the given AMS filaments loaded."""
    colors = colors or ["#FFFFFF"] * len(filament_types)
    trays = []
    for i, (t, c) in enumerate(zip(filament_types, colors, strict=False)):
        trays.append({"id": i, "tray_type": t, "tray_color": c, "tray_info_idx": ""})
    return SimpleNamespace(
        state="IDLE",
        raw_data={"ams": [{"id": 0, "tray": trays}], "vt_tray": [], "ams_extruder_map": {}},
    )


def _drying_status(filament_types: list[str], colors: list[str] | None = None) -> SimpleNamespace:
    """A printer whose AMS is drying, as it really reports: still ``IDLE``, with
    a countdown on the unit. Drying is no part of ``_is_printer_idle`` — this
    helper used to say ``RUNNING``, a state a drying idle printer never shows,
    so the tests built on it proved "idle beats printing" instead."""
    s = _idle_status(filament_types, colors)
    s.raw_data["ams"][0]["dry_time"] = 600
    return s


async def _make_printer_with_queue(db_session, printer_factory, **kwargs):
    p = await printer_factory(**kwargs)
    _test_models[p.id] = p.model
    pq = PrinterQueue(id=p.id, printer_id=p.id)
    db_session.add(pq)
    await db_session.commit()
    await db_session.refresh(pq)
    return p, pq


def _finished_status(filament_types: list[str], colors: list[str] | None = None) -> SimpleNamespace:
    """A printer sitting at FINISH — the only state (with FAILED) in which the
    plate-clear gate actually blocks dispatch."""
    s = _idle_status(filament_types, colors)
    s.state = "FINISH"
    return s


def _patch_printer_manager(idle_ids: set[int], status_map: dict | None = None, awaiting_ids: set[int] | None = None):
    """Mock the printer_manager singleton every module in this flow shares.

    Two paths to the SAME object — ``patch.multiple`` replaces attributes on it,
    so the eligibility read and the scheduler read see one mock. The third path,
    ``auto_queue_ams``, went with the matcher that used to live there.
    """
    status_map = status_map or {}
    awaiting_ids = awaiting_ids or set()

    def get_status_side_effect(pid):
        return status_map.get(pid, _idle_status(["PLA"]))

    def get_snapshot(pid):
        status = get_status_side_effect(pid)
        telemetry = FeedTelemetry()
        telemetry.observe({"print": status.raw_data}, _test_models.get(pid, "A1MINI"))
        return snapshot_from_state(
            pid,
            _test_models.get(pid, "A1MINI"),
            SimpleNamespace(connected=pid in idle_ids, connection_generation=1, feed_telemetry=telemetry),
        )

    def is_connected_side_effect(pid):
        return pid in idle_ids

    def is_awaiting_pc_side_effect(pid):
        return pid in awaiting_ids

    return (
        patch.multiple(
            "backend.app.services.auto_queue_eligibility.printer_manager",
            is_connected=is_connected_side_effect,
            get_feed_snapshot=get_snapshot,
            get_status=get_status_side_effect,
            is_awaiting_plate_clear=is_awaiting_pc_side_effect,
        ),
        patch.multiple(
            "backend.app.services.print_scheduler.printer_manager",
            is_connected=is_connected_side_effect,
            get_feed_snapshot=get_snapshot,
            get_status=get_status_side_effect,
            is_awaiting_plate_clear=is_awaiting_pc_side_effect,
        ),
    )


@pytest.fixture
async def scheduler(monkeypatch, db_session):
    """Yield an AutoQueueScheduler that uses the test db_session."""
    sch = AutoQueueScheduler()

    # Override async_session so tick() uses our test session
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    monkeypatch.setattr("backend.app.services.auto_queue_scheduler.async_session", _session_ctx)
    return sch


class TestAutoQueueSchedulerTick:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_assigns_to_idle_printer_with_matching_model(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")

        item = routing_item(
            target_model="A1MINI",
            status="pending",
            position=1,
            auto_eject=True,
            auto_eject_settings={"difference_threshold": 2.5, "skip_check": True},
        )
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with (
            p_elig,
            p_sched,
            patch(
                "backend.app.services.auto_queue_scheduler.ws_manager.send_queue_changed", new_callable=AsyncMock
            ) as queue_changed,
        ):
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "assigned"
        assert item.assigned_to_item_id is not None
        assert item.assigned_at is not None
        assert item.waiting_reason is None

        # Verify per-printer item was created
        from sqlalchemy import select

        result = await db_session.execute(select(PrintQueueItem).where(PrintQueueItem.queue_id == pq.id))
        pq_items = result.scalars().all()
        assert len(pq_items) == 1
        assert pq_items[0].source_auto_item_id == item.id
        # The lineage a slicer connector follows: the AutoQueue job's immutable identity, not its reusable id.
        assert item.recovery_identity and pq_items[0].source_auto_identity == item.recovery_identity
        assert pq_items[0].auto_eject is True
        assert pq_items[0].auto_eject_settings == {"difference_threshold": 2.5, "skip_check": True}
        assert pq_items[0].position == 1
        await db_session.refresh(pq)
        assert pq.pending_count == 1
        queue_changed.assert_awaited_once_with(printer.id)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_slicer_connectors_choices_survive_promotion(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """G03 D2: the options a slicer connector sent for an AutoQueue target ride ``slicer_options`` and are
        laid over the profile when the job is handed to a printer -- in the connector's own shapes."""
        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        item = routing_item(
            target_model="A1MINI",
            status="pending",
            position=1,
            slicer_options={"bed_levelling": "off", "flow_cali": "auto", "timelapse": True, "layer_inspect": True},
        )
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with (
            p_elig,
            p_sched,
            patch("backend.app.services.auto_queue_scheduler.ws_manager.send_queue_changed", new_callable=AsyncMock),
        ):
            await scheduler.tick()

        row = (await db_session.execute(select(PrintQueueItem).where(PrintQueueItem.queue_id == pq.id))).scalar_one()
        assert (row.bed_levelling_mode, row.bed_levelling) == ("off", False)
        assert row.flow_cali_mode == "auto"
        assert (row.timelapse, row.layer_inspect) == (True, True)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_connector_job_runs_no_macros_or_injection_whatever_the_owners_profile(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """G03 follow-up: the connector forces swap macros and G-code injection off, as for a printer target.
        The owner's saved profile asks for both on a swap printer; the source declares nothing, so without
        the overlay the swap request is refused there and the job never lands."""
        from backend.app.services import connector_submissions as cs

        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        printer.swap_mode_enabled = True
        entry = {
            "target": {"kind": "auto"},
            "options": {"bed_levelling": "auto", "flow_cali": "auto", "timelapse": False, "layer_inspect": False},
        }
        item = routing_item(
            target_model="A1MINI", status="pending", position=1, slicer_options=cs._auto_slicer_options(entry)
        )
        db_session.add(item)
        await db_session.commit()
        profile = SimpleNamespace(
            for_printer_queue=lambda: {
                "execute_swap_macros": True,
                "swap_macro_events": ["swap_mode_start"],
                "gcode_injection": True,
            }
        )

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with (
            p_elig,
            p_sched,
            patch("backend.app.services.auto_queue_scheduler.ws_manager.send_queue_changed", new_callable=AsyncMock),
            patch("backend.app.services.auto_queue_scheduler.preference_options", new=AsyncMock(return_value=profile)),
        ):
            await scheduler.tick()

        row = (await db_session.execute(select(PrintQueueItem).where(PrintQueueItem.queue_id == pq.id))).scalar_one()
        assert (row.execute_swap_macros, row.swap_macro_events) == (False, None)
        assert row.gcode_injection is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_assignment_recounts_skipped_and_is_idempotent(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        from backend.app.services.queue_counters import update_queue_counters

        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(PrintQueueItem(queue_id=pq.id, status="skipped", position=1))
        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()
            await scheduler.tick()

        await db_session.refresh(pq)
        assert (pq.pending_count, pq.skipped_count) == (1, 1)
        rows = (await db_session.scalars(select(PrintQueueItem).where(PrintQueueItem.queue_id == pq.id))).all()
        assert len(rows) == 2
        promoted = next(row for row in rows if row.source_auto_item_id == item.id)
        # The existing dispatch counter path removes printing rows from pending.
        promoted.status = "printing"
        await db_session.flush()
        await update_queue_counters(db_session, pq.id)
        await db_session.commit()
        await db_session.refresh(pq)
        assert (pq.pending_count, pq.skipped_count) == (0, 1)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_counter_failure_rolls_back_assignment(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        from backend.app.services.queue_counters import update_queue_counters

        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()
        queue_id = pq.id

        async def fail_after_recount(db, qid):
            await update_queue_counters(db, qid)
            await db.flush()
            raise RuntimeError("counter write failed")

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with (
            p_elig,
            p_sched,
            patch("backend.app.services.auto_queue_scheduler.update_queue_counters", side_effect=fail_after_recount),
            pytest.raises(RuntimeError, match="counter write failed"),
        ):
            await scheduler._assign(db_session, item, printer)

        await db_session.commit()
        await db_session.refresh(pq)
        await db_session.refresh(item)
        assert pq.pending_count == 0
        assert item.status == "pending"
        assert item.assigned_to_item_id is None
        assert not (await db_session.scalars(select(PrintQueueItem).where(PrintQueueItem.queue_id == queue_id))).all()

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("allow_base_material_match,assigned", [(True, True), (False, False)])
    async def test_a_profile_only_retag_inside_the_tick_defers_only_a_job_that_asked_for_the_profile(
        self,
        db_session,
        scheduler,
        printer_factory,
        routing_item,
        monkeypatch,
        allow_base_material_match,
        assigned,
    ) -> None:
        """Routing and assignment are two reads of the feed, and a spool can be
        re-profiled between them.

        ``_assign`` re-reads the feed before it claims the row. Read RAW, a
        variant-only retag moves the marker — and for a job that said «any ABS
        will do» that is a fact its own plan had already been told to ignore, so
        the placement died on ``Filament routing evidence changed`` and the tick
        logged a full stack trace for something benign. With the option off the
        profile IS part of what the job asked for, and the refusal is right.
        """
        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        item = routing_item(
            target_model="A1MINI",
            status="pending",
            position=1,
            allow_base_material_match=allow_base_material_match,
        )
        db_session.add(item)
        await db_session.commit()

        status = _idle_status(["PLA"])
        assign = AutoQueueScheduler._assign

        async def retag_then_assign(self, db, auto_item, target, *args, **kwargs):
            status.raw_data["ams"][0]["tray"][0]["tray_info_idx"] = "GFA01"
            return await assign(self, db, auto_item, target, *args, **kwargs)

        monkeypatch.setattr(AutoQueueScheduler, "_assign", retag_then_assign)
        p_elig, p_sched = _patch_printer_manager({printer.id}, {printer.id: status})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        rows = (
            (await db_session.execute(select(PrintQueueItem).where(PrintQueueItem.queue_id == pq.id))).scalars().all()
        )
        assert (item.status == "assigned") == assigned
        assert len(rows) == (1 if assigned else 0)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_sets_waiting_reason_when_no_printer_matches(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        # P1S printer, but auto item wants A1MINI → no match
        await _make_printer_with_queue(db_session, printer_factory, model="P1S")

        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager(set())
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "pending"
        assert item.waiting_reason is not None
        assert "A1 Mini" in item.waiting_reason

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_stalled_tick_says_so_at_info(
        self, db_session, scheduler, printer_factory, caplog, routing_item
    ) -> None:
        """The visibility gap behind an unexplainable support bundle.

        A farm reported "the queue stopped moving". Three support bundles came
        back with no errors, because the only trace of a tick that placed
        nothing was a DEBUG line — invisible at the INFO level those bundles are
        collected at. The reason was computed and written to the row all along;
        it simply never reached the log.
        """
        await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager(set())
        with caplog.at_level("INFO"), p_elig, p_sched:
            await scheduler.tick()

        assert "placed nothing this tick" in caplog.text
        assert "A1 Mini" in caplog.text, "the reason itself has to be in the log, not just the fact of a stall"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_persistent_stall_does_not_repeat_every_tick(
        self, db_session, scheduler, printer_factory, caplog, routing_item
    ) -> None:
        """At 30s a permanently stuck queue would write 120 identical lines an
        hour and bury everything else in the support log."""
        await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager(set())
        with caplog.at_level("INFO"), p_elig, p_sched:
            await scheduler.tick()
            await scheduler.tick()
            await scheduler.tick()

        assert caplog.text.count("placed nothing this tick") == 1


class TestRoutingIsNotDispatching:
    """Readiness stopped being a filter here (see the module docstring of
    ``auto_queue_eligibility``).

    A printer held by the plate-clear gate used to be excluded from routing and
    reported as "Busy" — a farm operator saw three idle machines described as
    busy, and no Clear Plate prompt anywhere, because that prompt renders off
    the *printer's own queue* and auto-queue was refusing to put anything in it.
    Placing the work is what makes the block visible and fixable; the
    per-printer scheduler still decides when it may actually start.
    """

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_gated_printer_still_receives_the_work(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager(
            {printer.id},
            status_map={printer.id: _finished_status(["PLA"])},
            awaiting_ids={printer.id},
        )
        with p_elig, p_sched:
            await scheduler.tick()

        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.status == "assigned", "the gate belongs to dispatch, not to routing"
        placed = (await db_session.execute(select(PrintQueueItem))).scalars().one()
        assert placed.queue_id == pq.id
        assert placed.status == "pending", "placed, not started – check_queue still holds it at the gate"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_ready_printer_is_preferred_over_a_gated_one(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """Not a filter, but still a preference — work should land where it can
        start now, when there is a choice."""
        gated, gated_q = await _make_printer_with_queue(db_session, printer_factory, name="gated", model="A1MINI")
        ready, ready_q = await _make_printer_with_queue(db_session, printer_factory, name="ready", model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager(
            {gated.id, ready.id},
            status_map={gated.id: _finished_status(["PLA"]), ready.id: _idle_status(["PLA"])},
            awaiting_ids={gated.id},
        )
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().one()
        assert placed.queue_id == ready_q.id, "a printer that can start now should win the tie"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_ha_interlock_prefers_another_ready_printer(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        held, _ = await _make_printer_with_queue(db_session, printer_factory, name="held", model="A1MINI")
        ready, ready_q = await _make_printer_with_queue(db_session, printer_factory, name="ready", model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({held.id, ready.id})
        with (
            p_elig,
            p_sched,
            patch(
                "backend.app.services.ha_sensor_manager.ha_sensor_manager.blocked_printers",
                new=AsyncMock(return_value={held.id: "door open"}),
            ),
        ):
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().one()
        assert placed.queue_id == ready_q.id


class TestRequirePreviousSuccessRoutesAround:
    """The distributor tier reads the gate differently from the per-printer one,
    on purpose. Upstream has one flat queue and can only mark the item skipped;
    we have somewhere else to send it, so a printer whose last print failed is
    simply not a candidate for a gated item — one bad machine must not stop a
    farm. Only when every candidate has just failed does the item wait, and a
    success on any of them undoes that by itself.
    """

    @staticmethod
    async def _finish(db_session, queue_id: int, status: str, minutes_ago: int) -> None:
        db_session.add(
            PrintQueueItem(
                queue_id=queue_id,
                status=status,
                position=0,
                completed_at=datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc) - timedelta(minutes=minutes_ago),
            )
        )
        await db_session.commit()

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("returned", [False, True])
    async def test_a_gated_item_goes_to_the_healthy_printer(
        self, db_session, scheduler, printer_factory, routing_item, returned
    ) -> None:
        broken, broken_q = await _make_printer_with_queue(db_session, printer_factory, name="broken", model="A1MINI")
        healthy, healthy_q = await _make_printer_with_queue(db_session, printer_factory, name="healthy", model="A1MINI")
        await self._finish(db_session, broken_q.id, "failed", minutes_ago=5)

        row = routing_item(target_model="A1MINI", status="pending", position=1, require_previous_success=True)
        if returned:
            row.failed_return_count = 1
            row.failed_return_proof = {"version": 1, "last_failed_printer_identity": broken.connector_identity}
        db_session.add(row)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({broken.id, healthy.id})
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (
            (await db_session.execute(select(PrintQueueItem).where(PrintQueueItem.status == "pending"))).scalars().all()
        )
        assert len(placed) == 1
        assert placed[0].queue_id == healthy_q.id, "the gate must route around the failure, not sit on it"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_an_ungated_item_still_uses_the_printer(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        broken, broken_q = await _make_printer_with_queue(db_session, printer_factory, name="broken", model="A1MINI")
        await self._finish(db_session, broken_q.id, "failed", minutes_ago=5)

        db_session.add(
            routing_item(target_model="A1MINI", status="pending", position=1, require_previous_success=False)
        )
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({broken.id})
        with p_elig, p_sched:
            await scheduler.tick()

        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.status == "assigned"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_when_every_candidate_just_failed_the_reason_says_so(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        broken, broken_q = await _make_printer_with_queue(db_session, printer_factory, name="broken", model="A1MINI")
        await self._finish(db_session, broken_q.id, "failed", minutes_ago=5)

        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1, require_previous_success=True))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({broken.id})
        with p_elig, p_sched:
            await scheduler.tick()

        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.status == "pending"
        assert "previous print failed" in (item.waiting_reason or "").lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_flag_is_carried_onto_the_per_printer_row(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """Eligibility only proves the printer was clean at routing time; the
        per-printer scheduler re-checks at dispatch, which needs the flag."""
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1, require_previous_success=True))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().one()
        assert placed.require_previous_success is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_label_is_carried_onto_the_per_printer_row(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """A job's own label, such as an order number, stays with it on the printer it is routed to (#3847)."""
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1, label="Order #7652"))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().one()
        assert placed.label == "Order #7652"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_acknowledging_the_failure_lets_the_waiting_job_through(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """G03 D4: no skipped row exists on this tier, so the printer's own acknowledgement is the release."""
        from backend.app.services.previous_print_gate import acknowledge_newest_failure

        broken, broken_q = await _make_printer_with_queue(db_session, printer_factory, name="broken", model="A1MINI")
        await self._finish(db_session, broken_q.id, "failed", minutes_ago=5)
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1, require_previous_success=True))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({broken.id})
        with p_elig, p_sched:
            await scheduler.tick()
            item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
            assert item.status == "pending"

            assert await acknowledge_newest_failure(db_session, broken_q.id) is True
            await db_session.commit()
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "assigned"
        placed = (await db_session.execute(select(PrintQueueItem).where(PrintQueueItem.status == "pending"))).scalars()
        assert [row.queue_id for row in placed] == [broken_q.id]


class TestAHaltedQueueGetsNoWork:
    """G03 E-3 (owner: do not give it work). A queue left ``paused`` / ``error`` by a cancelled or failed print
    dispatches nothing until Resume; placed there, a job sat while an identical printer idled."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("queue_status", ["paused", "error"])
    async def test_the_job_goes_to_the_printer_that_can_start_it(
        self, db_session, scheduler, printer_factory, routing_item, queue_status
    ) -> None:
        # The halted printer has the LOWER id: it won the tie before (``-printer.id``).
        halted, halted_q = await _make_printer_with_queue(db_session, printer_factory, name="halted", model="A1MINI")
        other, other_q = await _make_printer_with_queue(db_session, printer_factory, name="other", model="A1MINI")
        halted_q.status = queue_status
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({halted.id, other.id})
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().all()
        assert [row.queue_id for row in placed] == [other_q.id]

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("queue_status", ["paused", "error"])
    async def test_the_only_fit_printer_being_halted_keeps_the_job_waiting_and_names_it(
        self, db_session, scheduler, printer_factory, routing_item, queue_status
    ) -> None:
        halted, halted_q = await _make_printer_with_queue(db_session, printer_factory, name="halted", model="A1MINI")
        halted_q.status = queue_status
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({halted.id})
        with p_elig, p_sched:
            await scheduler.tick()

        assert (await db_session.execute(select(PrintQueueItem))).scalars().all() == []
        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.status == "pending"
        assert (item.waiting_reason or "").startswith("halted: ")
        assert "resume" in item.waiting_reason.lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_resuming_the_queue_lets_it_take_work_again(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        printer, queue = await _make_printer_with_queue(db_session, printer_factory, name="halted", model="A1MINI")
        queue.status = "error"
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()
            queue.status = "idle"
            await db_session.commit()
            await scheduler.tick()

        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.status == "assigned"

    def test_the_final_placement_refuses_a_halted_lane(self) -> None:
        """The router chose from an earlier read; the lane's own guard asks again under its lock."""
        from backend.app.services.printer_occupancy import (
            PrinterOccupancyConflict,
            QueueOccupancy,
            require_auto_placement,
        )

        for status in ("paused", "error"):
            occupancy = QueueOccupancy(
                queue=PrinterQueue(id=1, printer_id=1, status=status, is_paused=False),
                printing_item_ids=(),
                pending_rows=(),
            )
            with pytest.raises(PrinterOccupancyConflict):
                require_auto_placement(occupancy)
        require_auto_placement(
            QueueOccupancy(
                queue=PrinterQueue(id=1, printer_id=1, status="idle", is_paused=False),
                printing_item_ids=(),
                pending_rows=(),
            )
        )


class TestAnEmptyPlateChangerGetsNoWork:
    """Upstream #3575 (G02 N14, owner: filtered like a halted queue). A swap printer whose plate changer has no
    plate left is passed over -- and never woken -- until a person refills it."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_job_goes_to_the_printer_with_plates(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        # The empty printer has the LOWER id: it would win the tie.
        empty, _empty_q = await _make_printer_with_queue(
            db_session,
            printer_factory,
            name="empty",
            model="A1MINI",
            swap_mode_enabled=True,
            plate_capacity=5,
            plates_remaining=0,
        )
        other, other_q = await _make_printer_with_queue(db_session, printer_factory, name="other", model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({empty.id, other.id})
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().all()
        assert [row.queue_id for row in placed] == [other_q.id]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_only_fit_printer_being_empty_keeps_the_job_waiting_and_names_it(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        empty, _queue = await _make_printer_with_queue(
            db_session,
            printer_factory,
            name="empty",
            model="A1MINI",
            swap_mode_enabled=True,
            plate_capacity=5,
            plates_remaining=0,
        )
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({empty.id})
        with p_elig, p_sched:
            await scheduler.tick()

        assert (await db_session.execute(select(PrintQueueItem))).scalars().all() == []
        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.status == "pending"
        assert (item.waiting_reason or "").startswith("empty: ")
        assert "plate changer" in item.waiting_reason.lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_count_outside_swap_mode_is_not_read(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """Counted in Swap mode only (owner, 2026-12-14): a stored zero on a printer out of it stops nothing."""
        printer, queue = await _make_printer_with_queue(
            db_session,
            printer_factory,
            name="plain",
            model="A1MINI",
            swap_mode_enabled=False,
            plate_capacity=5,
            plates_remaining=0,
        )
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        placed = (await db_session.execute(select(PrintQueueItem))).scalars().all()
        assert [row.queue_id for row in placed] == [queue.id]


class TestAStalledQueueTellsTheOperator:
    """``on_queue_job_waiting`` was defined, wired to a provider column that
    defaults to enabled, given a per-chat Telegram toggle and en+uk templates —
    and never called by anything. On an unattended farm that silence is the
    failure: one bad print arms the gate, auto-queue stops routing to that
    printer, and the machine leaves the rotation with nobody told.
    """

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_operator_is_told_once_per_cause(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        sent = AsyncMock()
        p_elig, p_sched = _patch_printer_manager(set())
        with (
            patch("backend.app.services.notification_service.notification_service.on_queue_job_waiting", sent),
            p_elig,
            p_sched,
        ):
            await scheduler.tick()
            await scheduler.tick()
            await scheduler.tick()

        assert sent.await_count == 1, "a stuck queue must not message the operator every 30 seconds"
        assert "A1 Mini" in sent.await_args.kwargs["waiting_reason"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_tick_that_places_work_tells_nobody(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        sent = AsyncMock()
        p_elig, p_sched = _patch_printer_manager({printer.id})
        with (
            patch("backend.app.services.notification_service.notification_service.on_queue_job_waiting", sent),
            p_elig,
            p_sched,
        ):
            await scheduler.tick()

        sent.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_failing_notification_does_not_break_the_tick(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """Routing is the job; telling someone about it is not allowed to stop
        the scheduler from running the next tick."""
        await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()

        boom = AsyncMock(side_effect=RuntimeError("telegram is down"))
        p_elig, p_sched = _patch_printer_manager(set())
        with (
            patch("backend.app.services.notification_service.notification_service.on_queue_job_waiting", boom),
            p_elig,
            p_sched,
        ):
            await scheduler.tick()

        item = (await db_session.execute(select(AutoQueueItem))).scalars().one()
        assert item.waiting_reason is not None, "the reason still has to reach the row"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_busy_printer_excluded(self, db_session, scheduler, printer_factory, routing_item) -> None:
        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        # Mark queue as printing — should be in busy_printers
        pq.status = "printing"
        await db_session.commit()

        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "pending"
        assert item.waiting_reason is not None  # Busy: ...

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_batch_fan_out_2_printers_4_items(self, db_session, scheduler, printer_factory, routing_item) -> None:
        p1, _ = await _make_printer_with_queue(db_session, printer_factory, name="A1m-01", model="A1MINI")
        p2, _ = await _make_printer_with_queue(db_session, printer_factory, name="A1m-02", model="A1MINI")

        items = [
            routing_item(
                target_model="A1MINI",
                status="pending",
                position=i + 1,
                batch_id="batch-X",
            )
            for i in range(4)
        ]
        for it in items:
            db_session.add(it)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({p1.id, p2.id})
        with p_elig, p_sched:
            await scheduler.tick()

        for it in items:
            await db_session.refresh(it)
        assigned_count = sum(1 for it in items if it.status == "assigned")
        pending_count = sum(1 for it in items if it.status == "pending")
        assert assigned_count == 2
        assert pending_count == 2
        queues = (
            await db_session.scalars(select(PrinterQueue).where(PrinterQueue.printer_id.in_([p1.id, p2.id])))
        ).all()
        for queue in queues:
            await db_session.refresh(queue)
            assert queue.pending_count == 1

        # First two by position should be the assigned ones
        assert items[0].status == "assigned"
        assert items[1].status == "assigned"
        assert items[2].status == "pending"
        assert items[3].status == "pending"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skips_manual_start(self, db_session, scheduler, printer_factory, routing_item) -> None:
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")

        item = routing_item(target_model="A1MINI", status="pending", position=1, manual_start=True)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "pending"  # Skipped, never visited

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skips_future_scheduled(self, db_session, scheduler, printer_factory, routing_item) -> None:
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")

        future = datetime.now(timezone.utc) + timedelta(hours=1)
        item = routing_item(target_model="A1MINI", status="pending", position=1, scheduled_time=future)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "pending"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_sjf_been_jumped_marks_longer_peers(
        self, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        # Enable SJF
        sjf = Settings(key="queue_shortest_first", value="true")
        db_session.add(sjf)

        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")

        # 3 items: long-unknown, short, long-known.
        # ORDER BY (sjf): target_model, been_jumped DESC, print_time ASC NULLS LAST, position
        # Without been_jumped marks: short (300) comes first, then long_known (3600), then long_unknown (NULL last)
        long_unknown = routing_item(target_model="A1MINI", status="pending", position=1, print_time_seconds=None)
        short = routing_item(target_model="A1MINI", status="pending", position=2, print_time_seconds=300)
        long_known = routing_item(target_model="A1MINI", status="pending", position=3, print_time_seconds=3600)
        for it in (long_unknown, short, long_known):
            db_session.add(it)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id})
        with p_elig, p_sched:
            await scheduler.tick()

        # short should win the assignment (only 1 printer)
        for it in (long_unknown, short, long_known):
            await db_session.refresh(it)

        assert short.status == "assigned"

        # long_unknown was at position 1 (earlier than short) and has unknown time
        # → should be marked been_jumped
        assert long_unknown.been_jumped is True

        # long_known is at position 3 (LATER than short, which is position 2)
        # → should NOT be marked (only earlier-positioned peers get jumped)
        assert long_known.been_jumped is False


class TestAutoQueueDryingPriority:
    """Drying never keeps work off a printer — routing is not dispatching. With
    ``queue_drying_block`` off a print simply takes the printer, so a drying
    printer is as good as a free one. With it on, the cycle holds the printer's
    queue: the job is still routed there when it is the only fit printer (the
    wait shows on its row), but an equally fit printer that is NOT held wins —
    a rank term, never a gate (upstream 1ffcfa260, adapted)."""

    @staticmethod
    def _mark_drying(monkeypatch, printer_id: int, *, scheduled: bool = False) -> None:
        from backend.app.services.print_scheduler import scheduler as print_scheduler_singleton

        monkeypatch.setitem(print_scheduler_singleton._drying_in_progress, printer_id, time.monotonic())
        if scheduled:
            # A scheduled-drying cycle holds through the same dict, plus its own set.
            monkeypatch.setattr(print_scheduler_singleton, "_scheduled_drying_printers", {printer_id})

    async def _route_one_job_between(
        self, monkeypatch, db_session, scheduler, printer_factory, routing_item, *, scheduled: bool = False
    ):
        """Two fit A1 minis, the FIRST one (lower id — the tie-break's winner) drying.
        Returns ``(drying queue id, free queue id, queue id the job landed in)``."""
        drying_p, drying_pq = await _make_printer_with_queue(
            db_session, printer_factory, name="A1m-dry", model="A1MINI"
        )
        free_p, free_pq = await _make_printer_with_queue(db_session, printer_factory, name="A1m-free", model="A1MINI")
        self._mark_drying(monkeypatch, drying_p.id, scheduled=scheduled)

        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        status_map = {drying_p.id: _drying_status(["PLA"]), free_p.id: _idle_status(["PLA"])}
        p_elig, p_sched = _patch_printer_manager({drying_p.id, free_p.id}, status_map)
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "assigned"
        pq_items = (await db_session.execute(select(PrintQueueItem))).scalars().all()
        assert len(pq_items) == 1
        return drying_pq.id, free_pq.id, pq_items[0].queue_id

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_drying_printer_eligible_when_block_disabled(
        self, monkeypatch, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        printer, pq = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        self._mark_drying(monkeypatch, printer.id)

        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id}, {printer.id: _drying_status(["PLA"])})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        assert item.status == "assigned"  # print takes priority over drying
        assert item.assigned_to_item_id is not None

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_drying_printer_is_still_routed_to_when_the_block_is_on(
        self, monkeypatch, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        db_session.add(Settings(key="queue_drying_block", value="true"))
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        self._mark_drying(monkeypatch, printer.id)

        item = routing_item(target_model="A1MINI", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({printer.id}, {printer.id: _drying_status(["PLA"])})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(item)
        # ``queue_drying_block`` answers "may a print interrupt drying?", which is
        # a dispatch question — check_queue still honours it. Routing the item to
        # the printer's queue costs nothing and makes the wait visible.
        assert item.status == "assigned"

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("scheduled", [False, True], ids=["auto-drying", "scheduled-drying"])
    async def test_a_free_printer_is_preferred_to_one_drying_and_holding_its_queue(
        self, monkeypatch, db_session, scheduler, printer_factory, routing_item, scheduled
    ) -> None:
        """Both printers are IDLE and fit; the drying one would win the id
        tie-break. Under block mode the job would sit behind its cycle for hours
        while the free printer stood idle — and nothing moves a routed row back."""
        db_session.add(Settings(key="queue_drying_block", value="true"))

        _drying, free, landed = await self._route_one_job_between(
            monkeypatch, db_session, scheduler, printer_factory, routing_item, scheduled=scheduled
        )

        assert landed == free

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_with_the_block_off_drying_is_no_reason_to_prefer_another_printer(
        self, monkeypatch, db_session, scheduler, printer_factory, routing_item
    ) -> None:
        """The print takes the printer and the cycle yields: the drying printer
        is exactly as ready as the free one, so the ordinary tie-break decides."""
        drying, _free, landed = await self._route_one_job_between(
            monkeypatch, db_session, scheduler, printer_factory, routing_item
        )

        assert landed == drying


class TestScheduledAutoQueueCandidates:
    """Queue pre-drying asks which printers a scheduled «any printer of model X»
    job could run on (upstream 1ffcfa260 leg 3) — of the router's own source of
    candidates, without routing the job before its time."""

    @staticmethod
    def _in(hours: float) -> datetime:
        return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=hours)

    @staticmethod
    async def _candidates(db_session) -> set[int]:
        from backend.app.services.print_scheduler import PrintScheduler

        return await PrintScheduler()._scheduled_auto_queue_printers(db_session)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_every_printer_the_job_could_run_on_and_no_other(
        self, db_session, printer_factory, routing_item
    ) -> None:
        from backend.app.models.printer_location import PrinterLocation

        here = PrinterLocation(name="Here", name_key="here")
        elsewhere = PrinterLocation(name="Elsewhere", name_key="elsewhere")
        db_session.add_all([here, elsewhere])
        await db_session.commit()

        fit_a, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", location_id=here.id)
        fit_b, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", location_id=here.id)
        await _make_printer_with_queue(db_session, printer_factory, model="X1C", location_id=here.id)
        await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", location_id=elsewhere.id)
        _excluded, excluded_queue = await _make_printer_with_queue(
            db_session, printer_factory, model="A1MINI", location_id=here.id
        )
        excluded_queue.auto_distribute_eligible = False
        await _make_printer_with_queue(
            db_session, printer_factory, model="A1MINI", location_id=here.id, is_active=False
        )

        db_session.add(
            routing_item(
                target_model="A1MINI",
                target_location_id=here.id,
                status="pending",
                position=1,
                scheduled_time=self._in(3),
            )
        )
        await db_session.commit()

        assert await self._candidates(db_session) == {fit_a.id, fit_b.id}

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize(
        "row",
        [
            {"scheduled_time": None},
            {"scheduled_time": 13},
            {"scheduled_time": 3, "manual_start": True},
            {"scheduled_time": 3, "status": "assigned"},
            {"scheduled_time": 3, "cancelled_at": -1},
        ],
        ids=["unscheduled", "beyond-twelve-hours", "manual-start", "already-routed", "cancelled"],
    )
    async def test_a_job_that_is_no_deadline_names_no_printer(
        self, db_session, printer_factory, routing_item, row
    ) -> None:
        await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        fields = {"target_model": "A1MINI", "status": "pending", "position": 1, **row}
        for key in ("scheduled_time", "cancelled_at"):
            if fields.get(key) is not None:
                fields[key] = self._in(fields[key])
        db_session.add(routing_item(**fields))
        await db_session.commit()

        assert await self._candidates(db_session) == set()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_job_whose_time_has_come_still_counts_until_it_is_routed(
        self, db_session, printer_factory, routing_item
    ) -> None:
        """Otherwise the cycle dried FOR the job would be stopped in the gap
        between its time coming and the router placing it."""
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(
            routing_item(target_model="A1MINI", status="pending", position=1, scheduled_time=self._in(-0.05))
        )
        await db_session.commit()

        assert await self._candidates(db_session) == {printer.id}


# ---------- rebalancing across models (spec 2026-09-10) ----------


def _plate_file(tmp_path, filename: str, model: str, *, seconds: int, hooks: int) -> LibraryFile:
    """A sliced single-plate file for ``model`` making ``hooks`` hooks in ``seconds``.

    A real routing 3MF on disk, because the rebalancer reads the target plate
    through the strict source reader before it converts anything — and the 3MF's
    own ``prediction`` carries ``seconds`` too, since the plan decides on
    ``file_metadata`` while the converted row's estimate comes from the read.
    """
    path = write_routing_3mf(
        tmp_path / filename,
        {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]},
        model=model,
        prediction=seconds,
    )
    return LibraryFile(
        filename=filename,
        file_path=str(path),
        file_size=path.stat().st_size,
        file_type="gcode",
        file_metadata={
            "sliced_for_model": model,
            "print_time_seconds": seconds,
            "plates": [
                {
                    "index": 1,
                    "printable_objects": {str(i + 1): ("hook" if i == 0 else f"hook_{i + 1}") for i in range(hooks)},
                    "print_time_seconds": seconds,
                    "filaments": [{"slot_id": 1, "type": "PLA"}],
                }
            ],
        },
    )


async def rebalance_farm(db_session, printer_factory, tmp_path, *, mini_seconds: int = 1000):
    """One P1S two hours into a print, one idle A1 mini; a 6-hook order line with one
    pending P1S print of a 6-hook plate; the same hooks sliced two per plate for the mini.

    Returns a namespace: p1s, mini, mini_q, big, small, project, line, item.
    """
    p1s, p1s_q = await _make_printer_with_queue(db_session, printer_factory, name="P1S-1", model="P1S")
    mini, mini_q = await _make_printer_with_queue(db_session, printer_factory, name="Mini-1", model="A1MINI")
    p1s_q.status = "printing"
    db_session.add(
        PrintArchive(
            printer_id=p1s.id, status="printing", print_time_seconds=7200, filename="running", file_path="", file_size=0
        )
    )
    big = _plate_file(tmp_path, "hooks-p1s.gcode.3mf", "P1S", seconds=3600, hooks=6)
    small = _plate_file(tmp_path, "hooks-mini.gcode.3mf", "A1MINI", seconds=mini_seconds, hooks=2)
    product = Product(name="Hook")
    db_session.add_all([big, small, product])
    await db_session.flush()
    db_session.add_all(
        [
            ProductPart(
                product_id=product.id, kind="printed", name="hook", name_key="hook", qty_per_unit=1, aliases=["hook"]
            ),
            ProductPlate(product_id=product.id, library_file_id=big.id, plate_index=0),
            ProductPlate(product_id=product.id, library_file_id=small.id, plate_index=0),
        ]
    )
    project = Project(name="Hooks", status="active")
    db_session.add(project)
    await db_session.flush()
    line = ProjectLine(project_id=project.id, product_id=product.id, quantity=6)
    db_session.add(line)
    await db_session.flush()
    item = AutoQueueItem(
        library_file_id=big.id,
        plate_id=1,
        project_id=project.id,
        project_line_id=line.id,
        target_model="P1S",
        required_filament_types=json.dumps(["PLA"]),
        print_time_seconds=3600,
        status="pending",
        position=1,
    )
    db_session.add(item)
    await db_session.commit()
    return SimpleNamespace(
        p1s=p1s, mini=mini, mini_q=mini_q, big=big, small=small, project=project, line=line, item=item
    )


async def _pending_rows(db_session) -> list[AutoQueueItem]:
    return list(
        (
            await db_session.execute(
                select(AutoQueueItem)
                .where(AutoQueueItem.status == "pending")
                .order_by(AutoQueueItem.position, AutoQueueItem.id)
            )
        )
        .scalars()
        .all()
    )


class TestRebalanceAcrossModels:
    """The tick moves a busy model's pending line work to an idle model when that
    finishes sooner — parts-based (6 hooks → three 2-hook mini prints), behind a
    setting that is off by default, and never touching what the operator pinned."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_setting_off_moves_nothing(self, db_session, scheduler, printer_factory, tmp_path) -> None:
        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(farm.item)
        assert (farm.item.status, farm.item.target_model, farm.item.rebalanced_at) == ("pending", "P1S", None)
        assert len(await _pending_rows(db_session)) == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_setting_on_moves_six_hooks_as_three_mini_prints_and_the_next_tick_places_one(
        self, db_session, scheduler, printer_factory, tmp_path
    ) -> None:
        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()

        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()

        rows = await _pending_rows(db_session)
        assert len(rows) == 3, "one converted in place, two created"
        converted = next(r for r in rows if r.id == farm.item.id)
        assert (converted.library_file_id, model_key(converted.target_model), converted.plate_id) == (
            farm.small.id,
            model_key("A1MINI"),
            1,
        )
        assert converted.rebalanced_from_model == "P1S" and converted.rebalanced_at is not None
        assert converted.print_time_seconds == 1000 and converted.position == 1
        assert json.loads(converted.required_filament_types) == ["PLA"]
        for r in rows:
            assert (r.project_line_id, r.project_id, model_key(r.target_model)) == (
                farm.line.id,
                farm.project.id,
                model_key("A1MINI"),
            )
            assert r.rebalanced_from_model == "P1S" and r.batch_id == converted.batch_id and r.batch_id is not None

        with p_elig, p_sched:
            await scheduler.tick()
        placed = (await db_session.execute(select(PrintQueueItem))).scalars().all()
        assert len(placed) == 1 and placed[0].queue_id == farm.mini_q.id
        assert placed[0].source_auto_item_id == converted.id, "the converted row is first in queue order"
        assert len(await _pending_rows(db_session)) == 2

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_slower_model_does_not_take_the_work(
        self, db_session, scheduler, printer_factory, tmp_path
    ) -> None:
        """Three mini prints of 5000 s = 15000 s; home is free in 7200 s and prints in 3600 s = 10800 s."""
        farm = await rebalance_farm(db_session, printer_factory, tmp_path, mini_seconds=5000)
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()
        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(farm.item)
        assert (farm.item.target_model, farm.item.rebalanced_at) == ("P1S", None)
        assert len(await _pending_rows(db_session)) == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_gated_receiver_only_looks_free(self, db_session, scheduler, printer_factory, tmp_path) -> None:
        """An empty queue is not readiness: a mini still waiting for its plate clear receives nothing."""
        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()
        p_elig, p_sched = _patch_printer_manager(
            {farm.p1s.id, farm.mini.id},
            status_map={farm.mini.id: _finished_status(["PLA"])},
            awaiting_ids={farm.mini.id},
        )
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(farm.item)
        assert farm.item.target_model == "P1S"
        assert len(await _pending_rows(db_session)) == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("queue_status", ["paused", "error"])
    async def test_a_queue_that_would_never_dispatch_is_no_home(
        self, db_session, scheduler, printer_factory, tmp_path, queue_status
    ) -> None:
        """A paused or errored queue may not RECEIVE work: ``check_queue`` never
        dispatches from one, so the move would land there, the next tick would answer
        ``home_model_idle`` for ever, and nothing would print."""
        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        farm.mini_q.status = queue_status
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()
        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(farm.item)
        assert (farm.item.target_model, farm.item.rebalanced_at) == ("P1S", None)
        assert len(await _pending_rows(db_session)) == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_pinned_item_stays(self, db_session, scheduler, printer_factory, tmp_path) -> None:
        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        farm.item.filament_overrides = json.dumps(
            [{"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "force_color_match": True}]
        )
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()
        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(farm.item)
        assert (farm.item.target_model, farm.item.rebalanced_at) == ("P1S", None)
        assert len(await _pending_rows(db_session)) == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_line_is_left_alone_for_five_minutes_after_a_move(
        self, db_session, scheduler, printer_factory, tmp_path
    ) -> None:
        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()
        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()
        moved = await _pending_rows(db_session)
        assert len(moved) == 3

        # Park the moved prints (staged rows are neither placed nor moved) so the
        # mini stays idle — then the ONLY thing between a second P1S print of the
        # same line and that idle mini is the cooldown.
        for row in moved:
            row.manual_start = True
        second = AutoQueueItem(
            library_file_id=farm.big.id,
            plate_id=1,
            project_id=farm.project.id,
            project_line_id=farm.line.id,
            target_model="P1S",
            required_filament_types=json.dumps(["PLA"]),
            print_time_seconds=3600,
            status="pending",
            position=9,
        )
        db_session.add(second)
        await db_session.commit()
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(second)
        assert (second.target_model, second.rebalanced_at) == ("P1S", None), "cooldown: the line was moved seconds ago"

        # Ten minutes later the line is fair game again.
        for row in moved:
            row.rebalanced_at = row.rebalanced_at - timedelta(minutes=10)
        await db_session.commit()
        with p_elig, p_sched:
            await scheduler.tick()
        await db_session.refresh(second)
        assert second.rebalanced_from_model == "P1S" and model_key(second.target_model) == model_key("A1MINI")

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_creation_that_refuses_leaves_the_row_exactly_as_it_was(
        self, monkeypatch, db_session, scheduler, printer_factory, tmp_path
    ) -> None:
        """A move is all-or-nothing, and the companions' order check refusing is where that is decided.

        The order the companions are filed under is checked as the public add
        checks it (a dangling ``project_id``, a line that is not the order's, a
        closed order) and the tick's blanket ``except`` swallows a refusal, so a
        conversion that outlived it would leave the line ONE print of a 2-hook
        plate where six hooks were owed, and never say that four went missing.
        The conversion and the companions are one transaction (spec
        rebalance-companion-atomicity B-R3): the refusal rolls both back.
        """
        from backend.app.services import queue_rebalance

        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()

        async def _refuse(*_args, **_kwargs):
            raise HTTPException(404, "Project not found")

        monkeypatch.setattr(queue_rebalance, "resolve_link", _refuse)

        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()

        await db_session.refresh(farm.item)
        assert (farm.item.library_file_id, farm.item.plate_id, farm.item.target_model) == (
            farm.big.id,
            1,
            "P1S",
        )
        assert (farm.item.print_time_seconds, farm.item.batch_id) == (3600, None)
        assert (farm.item.rebalanced_at, farm.item.rebalanced_from_model) == (None, None)
        assert json.loads(farm.item.required_filament_types) == ["PLA"]
        assert len(await _pending_rows(db_session)) == 1, "no companion row was created either"

        # The same run, called directly, names the reason — and counts nothing.
        # ⚠️ Inside the patch: outside it no printer is connected, so the run
        # would refuse for want of a receiver and never reach the writer.
        with p_elig, p_sched:
            result = await queue_rebalance.rebalance(db_session, line_ids=[farm.line.id], force=True)
        assert (result.converted, result.created, result.moved_parts) == (0, 0, 0)
        assert (farm.item.id, "creation_failed") in result.skipped

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_companions_built_but_never_committed_vanish_with_the_conversion(
        self, monkeypatch, db_session, scheduler, printer_factory, tmp_path
    ) -> None:
        """Nothing of a move is committed before all of it is.

        The builder writes the two companions and flushes them beside the
        converted row, and the move fails right after. One rollback takes all
        three back: no companion stays filed under the line, unstamped (so no
        cooldown holds the line) and covering parts nobody owes — six hooks
        queued as ten — and nothing had to be deleted to get there.
        """
        from backend.app.services import queue_rebalance

        farm = await rebalance_farm(db_session, printer_factory, tmp_path)
        db_session.add(Settings(key="auto_queue_rebalance_models", value="true"))
        await db_session.commit()

        real_builder = queue_rebalance.build_auto_queue_rows

        async def _built_then_fail(*args, **kwargs):
            await real_builder(*args, **kwargs)
            raise RuntimeError("the move failed after its companions were flushed")

        monkeypatch.setattr(queue_rebalance, "build_auto_queue_rows", _built_then_fail)

        p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
        with p_elig, p_sched:
            await scheduler.tick()

        rows = await _pending_rows(db_session)
        assert len(rows) == 1, "the companions went back with the conversion"
        await db_session.refresh(farm.item)
        assert (farm.item.library_file_id, farm.item.plate_id, farm.item.target_model) == (farm.big.id, 1, "P1S")
        assert (farm.item.print_time_seconds, farm.item.batch_id) == (3600, None)
        assert (farm.item.rebalanced_at, farm.item.rebalanced_from_model) == (None, None)

        with p_elig, p_sched:
            result = await queue_rebalance.rebalance(db_session, line_ids=[farm.line.id], force=True)
        assert (result.converted, result.created, result.moved_parts) == (0, 0, 0)
        assert (farm.item.id, "creation_failed") in result.skipped
        assert len(await _pending_rows(db_session)) == 1


@pytest.mark.parametrize(
    ("prefer_lowest", "low_color", "low_remain", "expected"),
    [
        (True, "#FFFFFF", 12, "low"),
        (False, "#FFFFFF", 12, "high"),
        (True, "#FF0000", 12, "high"),
        (True, "#FFFFFF", -1, "high"),
    ],
)
async def test_remaining_filament_breaks_only_an_eligible_tie(
    db_session, printer_factory, routing_item, prefer_lowest, low_color, low_remain, expected
):
    high, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", serial_number="RANK-HIGH")
    low, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", serial_number="RANK-LOW")
    item = routing_item(target_model="A1MINI", status="pending", position=1)
    db_session.add(item)
    await db_session.commit()

    statuses = {high.id: _idle_status(["PLA"]), low.id: _idle_status(["PLA"], [low_color])}
    statuses[high.id].raw_data["ams"][0]["tray"][0]["remain"] = 64
    statuses[low.id].raw_data["ams"][0]["tray"][0]["remain"] = low_remain
    one, two = _patch_printer_manager({high.id, low.id}, statuses)
    with one, two:
        result = await find_eligible_printer(db_session, item, set(), prefer_lowest=prefer_lowest)
    assert result.printer.id == (low.id if expected == "low" else high.id)


# ---- C01: which printer an AutoQueue job takes among equal ones (upstream #3480 / #2915) ----


async def _two_equal_printers(db_session, printer_factory, routing_item, **second):
    first, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", serial_number="PICK-1")
    other, _ = await _make_printer_with_queue(
        db_session, printer_factory, model="A1MINI", serial_number="PICK-2", **second
    )
    assert first.id < other.id  # the old tie break would take ``first``
    item = routing_item(target_model="A1MINI", status="pending", position=1)
    db_session.add(item)
    await db_session.commit()
    return first, other, item


@pytest.mark.parametrize(
    ("order", "first_facts", "second_facts"),
    [
        ("fewest_hours", (30.0, None, None), (5.0, None, None)),
        ("most_hours", (5.0, None, None), (30.0, None, None)),
        ("least_recently_used", (0.0, -3600.0, None), (0.0, -86400.0, None)),
        ("least_recently_used", (0.0, -3600.0, None), (0.0, None, None)),
        ("priority", (0.0, None, None), (0.0, None, 3)),
        ("priority", (0.0, None, 7), (0.0, None, 3)),
    ],
)
async def test_the_order_picks_among_equal_printers(
    db_session, printer_factory, routing_item, order, first_facts, second_facts
):
    from backend.app.services.printer_pick_order import PickFacts, PickOrder

    first, other, item = await _two_equal_printers(db_session, printer_factory, routing_item)
    pick_order = PickOrder(order, {first.id: PickFacts(*first_facts), other.id: PickFacts(*second_facts)})
    one, two = _patch_printer_manager({first.id, other.id})
    with one, two:
        result = await find_eligible_printer(db_session, item, set(), pick_order=pick_order)
    assert result.printer.id == other.id


async def test_colours_still_win_over_the_order(db_session, printer_factory, routing_item):
    from backend.app.services.printer_pick_order import PickFacts, PickOrder

    first, other, item = await _two_equal_printers(db_session, printer_factory, routing_item)
    pick_order = PickOrder(
        "fewest_hours", {first.id: PickFacts(500.0, None, None), other.id: PickFacts(1.0, None, None)}
    )
    statuses = {first.id: _idle_status(["PLA"]), other.id: _idle_status(["PLA"], ["#FF0000"])}
    one, two = _patch_printer_manager({first.id, other.id}, statuses)
    with one, two:
        result = await find_eligible_printer(db_session, item, set(), pick_order=pick_order)
    assert result.printer.id == first.id


async def test_an_untouched_farm_routes_as_before(db_session, printer_factory, routing_item):
    """No setting, no hours, no priority, no archives: the remaining level, then the lower id — today's rank."""
    first, other, item = await _two_equal_printers(db_session, printer_factory, routing_item)
    statuses = {first.id: _idle_status(["PLA"]), other.id: _idle_status(["PLA"])}
    one, two = _patch_printer_manager({first.id, other.id}, statuses)
    with one, two:
        assert (await find_eligible_printer(db_session, item, set(), prefer_lowest=True)).printer.id == first.id
    statuses[first.id].raw_data["ams"][0]["tray"][0]["remain"] = 64
    statuses[other.id].raw_data["ams"][0]["tray"][0]["remain"] = 12
    one, two = _patch_printer_manager({first.id, other.id}, statuses)
    with one, two:
        assert (await find_eligible_printer(db_session, item, set(), prefer_lowest=True)).printer.id == other.id


async def test_the_order_is_read_when_not_handed_in(db_session, printer_factory, routing_item):
    first, other, item = await _two_equal_printers(db_session, printer_factory, routing_item, runtime_seconds=7200)
    db_session.add(Settings(key="model_dispatch_order", value="most_hours"))
    await db_session.commit()
    one, two = _patch_printer_manager({first.id, other.id})
    with one, two:
        result = await find_eligible_printer(db_session, item, set())
    assert result.printer.id == other.id


async def test_the_pass_reads_the_pick_order_once(db_session, scheduler, printer_factory, routing_item):
    from backend.app.services import printer_pick_order

    printers = [
        (await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", serial_number=f"ONCE-{n}"))[0]
        for n in range(2)
    ]
    for position in range(1, 4):
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=position))
    await db_session.commit()
    calls = []
    real = printer_pick_order.read_pick_order

    async def counted(db, *, now):
        calls.append(now)
        return await real(db, now=now)

    one, two = _patch_printer_manager({p.id for p in printers})
    with (
        one,
        two,
        patch("backend.app.services.auto_queue_scheduler.read_pick_order", counted),
        patch("backend.app.services.auto_queue_eligibility.read_pick_order", counted),
        patch("backend.app.services.auto_queue_scheduler.ws_manager.send_queue_changed", new_callable=AsyncMock),
    ):
        await scheduler.tick()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("group", "stats", "chosen"),
    [
        # The filament on the left (group 0 = slicer extruder 1 = MQTT 1): A's left is 0.2.
        (0, None, "b"),
        # On the right (group 1 = MQTT 0): A's right is 0.4, and A comes first.
        (1, None, "a"),
        # #3814: the CLI kept the source project's stats ("only the left is active")
        # while the slice grouped the filament right; the group decides.
        (1, ["Standard#1", "Standard#0"], "a"),
        # An H3C project's single stats entry, sliced for an H2D, is not read.
        (1, ["Standard#1"], "a"),
    ],
)
async def test_dual_nozzle_side_decides_the_printer_3814(db_session, printer_factory, tmp_path, group, stats, chosen):
    """G01·П1 §7: an H2D with 0.2 on the left and 0.4 on the right takes a 0.4 file
    only on its right; the AutoQueue then picks the H2D whose side fits."""
    a, _ = await _make_printer_with_queue(db_session, printer_factory, model="H2D")
    b, _ = await _make_printer_with_queue(db_session, printer_factory, model="H2D")
    settings = {"physical_extruder_map": ["1", "0"], "nozzle_diameter": ["0.4", "0.4"]}
    if stats is not None:
        settings["extruder_nozzle_stats"] = stats
    filaments = [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1", "group_id": group}]
    path = write_routing_3mf(tmp_path / "side.3mf", {1: filaments}, model="H2D", settings=settings)
    item = AutoQueueItem(
        library_file=LibraryFile(
            filename=path.name, file_path=str(path), file_type="gcode", file_size=path.stat().st_size
        ),
        target_model=None,
        status="pending",
        position=1,
    )
    db_session.add(item)
    await db_session.commit()

    def status(left, right):
        tray = {"id": 0, "tray_type": "PLA", "tray_color": "#FFFFFF"}
        return SimpleNamespace(
            state="IDLE",
            raw_data={
                "left_nozzle_diameter": left,
                "right_nozzle_diameter": right,
                "ams": [{"id": 0, "info": "0100", "tray": [tray]}, {"id": 1, "info": "0000", "tray": [tray]}],
            },
        )

    statuses = {a.id: status("0.2", "0.4"), b.id: status("0.4", "0.4")}
    eligibility, dispatch = _patch_printer_manager(set(statuses), statuses)
    with eligibility, dispatch:
        found = await find_eligible_printer(db_session, item, set())
    assert found.printer is not None
    assert found.printer.id == (a.id if chosen == "a" else b.id)

    if chosen == "b":
        # A alone: the file's left side is 0.4, A's left nozzle 0.2.
        only_a, only_a_dispatch = _patch_printer_manager({a.id}, statuses)
        with only_a, only_a_dispatch:
            refused = await find_eligible_printer(db_session, item, {b.id})
        assert refused.printer is None
        assert (a.id, "nozzle_mismatch") in {(f.printer_id, f.code) for f in refused.facts}


@pytest.mark.parametrize(
    ("model", "feed", "expected_mapping"),
    [
        ("A1MINI", "ams", [0]),
        ("A1MINI", "external", [254]),
        ("H2D", "ams", [0, 4]),
        ("H2D", "external", [254, 255]),
    ],
)
async def test_any_model_waits_for_matching_nozzles_before_placing(
    db_session, scheduler, printer_factory, tmp_path, model, feed, expected_mapping
):
    preferred, _ = await _make_printer_with_queue(db_session, printer_factory, model=model)
    alternative, chosen_queue = await _make_printer_with_queue(db_session, printer_factory, model=model)
    assert preferred.id < alternative.id  # The normal tie break favours the first printer.

    dual = model == "H2D"
    filaments = mixed_filaments() if dual else [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]
    nozzle_settings = DUAL_SETTINGS if dual else {"nozzle_diameter": ["0.4"]}
    path = write_routing_3mf(tmp_path / "nozzle.3mf", {1: filaments}, model=model, settings=nozzle_settings)
    item = AutoQueueItem(
        library_file=LibraryFile(
            filename=path.name, file_path=str(path), file_type="gcode", file_size=path.stat().st_size
        ),
        target_model=None,
        status="pending",
        position=1,
    )
    db_session.add(item)
    await db_session.commit()

    def status(diameter):
        trays = [{"id": i, "tray_type": f["type"], "tray_color": f["color"]} for i, f in enumerate(filaments)]
        raw_data = {"nozzle_diameter": "0.6" if dual else diameter}
        if dual:
            raw_data["left_nozzle_diameter"] = diameter
        if feed == "external":
            raw_data["ams"] = []
            raw_data["vt_tray"] = [{**tray, "id": 254 + i} for i, tray in enumerate(trays)]
        elif dual:
            raw_data["ams"] = [
                {"id": i, "info": info, "tray": [{**tray, "id": 0}]}
                for i, (info, tray) in enumerate(zip(("0100", "0000"), trays, strict=True))
            ]
        else:
            raw_data["ams"] = [{"id": 0, "tray": trays}]
        return SimpleNamespace(state="IDLE", raw_data=raw_data)

    statuses = {preferred.id: status("0.6"), alternative.id: status("0.6")}
    eligibility, dispatch = _patch_printer_manager(set(statuses), statuses)
    with eligibility, dispatch:
        refused = await find_eligible_printer(db_session, item, set())
        assert refused.printer is None
        assert {(f.printer_id, f.code) for f in refused.facts} == {
            (preferred.id, "nozzle_mismatch"),
            (alternative.id, "nozzle_mismatch"),
        }
        await scheduler.tick()
        await db_session.refresh(item)
        assert (item.status, item.assigned_to_item_id) == ("pending", None)
        assert not (await db_session.scalars(select(PrintQueueItem))).all()

        statuses[alternative.id] = status("0.4")
        await scheduler.tick()

    await db_session.refresh(item)
    (placed,) = (await db_session.scalars(select(PrintQueueItem))).all()
    assert (item.status, item.assigned_to_item_id) == ("assigned", placed.id)
    assert (placed.queue_id, placed.source_auto_item_id) == (chosen_queue.id, item.id)
    assert json.loads(placed.ams_mapping) == expected_mapping
