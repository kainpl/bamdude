"""One place from the queue pass to the printer's answer: the real pass, the real start and the real runner.

Only the printer itself is played (``dispatch_mocks``). At every stage somebody else asks for the room.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.services import background_dispatch as bd, print_scheduler as ps, stagger_gate
from backend.app.services.stagger_groups import StaggerGroupResolver
from backend.tests.integration.test_dispatch_attempt_outcome import a_queued_job
from backend.tests.integration.test_dispatch_without_original import (  # noqa: F401 - fixtures
    clean_spool_state,
    dispatch_mocks,
    drain,
    scheduler_with_captured_dispatch,
    sessions,
)

pytestmark = pytest.mark.integration


async def test_nobody_else_gets_the_room_from_the_pass_to_the_answer(
    db_session,
    test_engine,
    tmp_path,
    printer_factory,
    monkeypatch,
    sessions,  # noqa: F811
):
    printer_id, *_ = await a_queued_job(db_session, tmp_path, printer_factory, monkeypatch, "library")
    db_session.add_all(
        [
            Settings(key="stagger_enabled", value="true"),
            Settings(key="stagger_concurrent", value="1"),
            Settings(key="stagger_interval_minutes", value="5"),
        ]
    )
    await db_session.execute(update(Printer).where(Printer.id == printer_id).values(stagger_interval_minutes=12))
    await db_session.commit()

    now = 1000.0
    monkeypatch.setattr(stagger_gate, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(
        stagger_gate,
        "printer_manager",
        SimpleNamespace(get_status=lambda _p: SimpleNamespace(state="FINISH", temperatures={"bed": 25})),
    )
    stages = []

    def seen(stage: str, seconds: int) -> None:
        nonlocal now
        now += seconds
        gate = ps.scheduler.stagger
        gate.refresh(True)
        assert gate.peek(printer_id + 1, StaggerGroupResolver.global_only(), 1), f"the room was free: {stage}"
        (slot,) = gate.slots
        stages.append((stage, slot.printer_id, slot.attempt, slot.interval_seconds, slot.commanded))

    async def upload(*_args, **_kwargs):
        seen("upload", 600)
        return True

    async def preheat(*_args, on_heating=None, **_kwargs):
        await on_heating()
        assert ps.scheduler.stagger.slots[0].preheating_since == now
        seen("preheat", 600)

    async def answer(*_args, **_kwargs):
        seen("command", 250)
        return bd.RESPONSE_ACCEPTED

    service = dispatch_mocks(monkeypatch, async_sessionmaker(test_engine, expire_on_commit=False), upload=upload)
    monkeypatch.setattr("backend.app.services.preheat.preheat_and_soak", preheat)
    monkeypatch.setattr(service, "_await_print_response", answer)
    scheduler, spawned = scheduler_with_captured_dispatch(monkeypatch)
    monkeypatch.setattr(ps, "scheduler", scheduler)

    assert await scheduler.check_queue() is True
    seen("claimed", 0)
    assert await drain(spawned) == 1
    seen("answered", 100)

    assert [stage for stage, *_ in stages] == ["claimed", "upload", "preheat", "command", "answered"]
    assert {(owner, interval) for _, owner, _, interval, _ in stages} == {(printer_id, 720)}
    assert len({attempt for _, _, attempt, *_ in stages}) == 1
    assert [commanded for *_, commanded in stages] == [False, False, False, True, True]
