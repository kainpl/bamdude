"""Current printer economics are independent of historical archive charges."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.app.mcp_server.tools import reports
from backend.app.models.settings import Settings
from backend.app.models.smart_plug import SmartPlug
from backend.app.services import asset_valuations as av
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import RangeInput
from backend.app.services.maintenance_reset import Performer
from backend.tests.integration.test_mcp_reports_prints import add_print, grant

pytestmark = pytest.mark.integration
TOOL = "bamdude_get_printer_economics"


def period(**kw):
    end = datetime(2025, 3, 8, tzinfo=UTC)
    return RangeInput(**{"from": end - timedelta(days=7), "to": end, **kw})


async def read(db, access, **kw):
    return await reports.READERS[TOOL](db, access, period(**kw), "test")


async def test_scope_and_screen_permissions(db_session, printer_factory):
    db = db_session
    allowed = await printer_factory(name="Allowed")
    hidden = await printer_factory(name="Hidden")
    first = grant(printer_ids=frozenset({allowed.id}))
    result = await read(db, first)
    assert [p["id"] for p in result.data["printers"]] == [allowed.id]
    assert result.next_cursor is None
    assert (await read(db, grant(printer_ids=frozenset()))).data["printers"] == []
    assert hidden.name not in str(result.data)
    rights = frozenset({"printers:read", "smart_plugs:read", "stats:read", "archives:read_all"})
    for missing in rights:
        denied = grant(is_admin=False, permissions=rights - {missing})
        assert not reports.available(denied, TOOL)
        with pytest.raises(DiagnosticError):
            await reports.read(TOOL, denied, period(), "test")
    restricted = grant(is_admin=False, permissions=rights)
    assert reports.available(restricted, TOOL)
    assert "current_tariff" not in (await read(db, restricted)).data


async def test_tariff_wear_and_coverage(db_session, printer_factory):
    db = db_session
    p = await printer_factory(name="First")
    await printer_factory(name="Second")
    p.runtime_seconds = 3600
    p.print_hours_offset = 4
    db.add(Settings(key="energy_cost_per_kwh", value="0"))
    db.add(Settings(key="energy_price_source", value="homeassistant"))
    db.add(Settings(key="energy_price_ha_entity", value="sensor.private"))
    db.add(SmartPlug(printer_id=p.id, name="private", ip_address="127.0.0.1"))
    await db.flush()
    await av.commission(
        db,
        av.Subject.printer(p.id),
        new_price=100,
        full_life=10,
        worked=None,
        paid_price=None,
        note="private",
        performer=Performer.of_user(None),
    )
    p.runtime_seconds += 3600
    start = datetime(2025, 3, 1)
    await add_print(db, p, completed_at=start, energy_kwh=0, energy_cost=0, wear_cost=0)
    await add_print(db, p, completed_at=start, status="failed", cost=3)
    await add_print(db, p, completed_at=datetime(2025, 3, 8), cost=4)
    result = await read(db, grant(), limit=1)
    assert "private" not in str(result.data)
    assert result.data["current_tariff"] == {"per_kwh": 0, "source": "homeassistant"}
    row = result.data["printers"][0]
    assert row["attempts"] == 2
    assert row["known_attempts"] == {"filament_cost": 1, "energy_kwh": 1, "energy_cost": 1, "wear_cost": 1}
    assert row["hours"] == 6 and row["bound_plugs"] == 1
    assert row["depreciation"] == {
        "rate_per_hour": 10,
        "residual_value": 40,
        "remaining_hours": 4,
        "fully_depreciated": False,
    }
    assert result.next_cursor
    with pytest.raises(DiagnosticError):
        await read(db, grant(printer_ids=frozenset({p.id})), cursor=result.next_cursor)
    second = await read(db, grant(), cursor=result.next_cursor)
    assert second.next_cursor is None
    other = second.data["printers"][0]
    assert other["name"] == "Second" and other["attempts"] == 0
    assert other["flat_rate_per_hour"] is None and other["depreciation"] is None

    await av.revalue(
        db, av.Subject.printer(p.id), residual_value=18, remaining_life=2, note=None, performer=Performer.of_user(None)
    )
    p.print_hours_offset += 10
    await db.flush()
    latest = (await read(db, grant())).data["printers"][0]
    assert latest["depreciation"]["rate_per_hour"] == 9
    assert latest["depreciation"]["remaining_hours"] == 2
