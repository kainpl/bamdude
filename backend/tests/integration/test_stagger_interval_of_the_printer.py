"""The printer's own stagger interval holds from the leave to the answer, through both real runners and both doors."""

from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models.settings import Settings
from backend.app.services import print_scheduler as ps
from backend.app.services.stagger_gate import StaggerGate
from backend.tests.integration import test_filament_dispatch_lifecycle as lifecycle

_clear_synthetic_run_bindings = lifecycle._clear_synthetic_run_bindings

pytestmark = pytest.mark.integration


@pytest.fixture
def gate(monkeypatch):
    gate = StaggerGate()
    monkeypatch.setattr(ps.scheduler, "stagger", gate)
    return gate


async def _farm_of_five_minutes(db_session):
    db_session.add_all(
        [Settings(key="stagger_enabled", value="true"), Settings(key="stagger_interval_minutes", value="5")]
    )
    await db_session.commit()


@pytest.mark.parametrize("kind", ["print_library_file", "reprint_archive"])
@pytest.mark.parametrize("door", ["direct", "queue"])
async def test_the_printers_own_interval_survives_the_start_command(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch, gate, kind, door
):
    await _farm_of_five_minutes(db_session)
    marks: list[tuple[str, int]] = []
    for name in ("commanded", "answered"):
        real = getattr(gate, name)
        monkeypatch.setattr(gate, name, lambda p, a, i, name=name, real=real: (marks.append((name, i)), real(p, a, i)))

    async def printer(**kwargs):
        return await printer_factory(**{**kwargs, "stagger_interval_minutes": 12})

    await lifecycle.test_late_refusal_restores_source_and_does_not_count_a_print(
        db_session, test_engine, tmp_path, printer, monkeypatch, kind, door, "success"
    )

    assert marks == [("commanded", 720), ("answered", 720)]
    assert [(s.interval_seconds, s.commanded) for s in gate.slots] == [(720, True)]


async def test_a_print_from_the_screen_takes_the_printers_own_interval(
    db_session, test_engine, printer_factory, monkeypatch, gate
):
    from backend.app import main

    printer = await printer_factory(stagger_interval_minutes=12)
    await _farm_of_five_minutes(db_session)
    heating = SimpleNamespace(connected=True, state="PREPARE", temperatures={"bed": 20, "bed_target": 60})
    monkeypatch.setattr(ps, "async_session", async_sessionmaker(test_engine, expire_on_commit=False))
    monkeypatch.setattr(main.printer_manager, "get_status", lambda _p: heating)

    await main.maybe_register_external_stagger(printer.id)

    assert [(s.printer_id, s.interval_seconds, s.attempt) for s in gate.slots] == [(printer.id, 720, None)]
