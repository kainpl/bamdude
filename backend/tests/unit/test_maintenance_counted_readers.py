"""The readers of a maintenance task counted in prints or grams of filament (N47, upstream #3086).

The MQTT relay's alert names the unit, the bot's list prints the count in both languages, and m294
adds the counters once.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m294_printer_print_counters as m294
from backend.app.services.mqtt_relay import maintenance_alert_value
from backend.app.services.telegram_handlers import maintenance_handlers


def _item(interval_type, **values):
    base = {
        "interval_type": interval_type,
        "days_since_maintenance": None,
        "hours_since_maintenance": 0.0,
        "count_since_maintenance": None,
        "count_until_due": None,
    }
    base.update(values)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (_item("prints", count_since_maintenance=12.0), (12.0, "prints")),
        (_item("grams", count_since_maintenance=950.5), (950.5, "g")),
        (_item("days", days_since_maintenance=40.0), (40.0, "days")),
        (_item("hours", hours_since_maintenance=101.5), (101.5, "hours")),
        (_item(None, hours_since_maintenance=3.0), (3.0, "hours")),
    ],
)
def test_the_mqtt_alert_names_the_unit(item, expected):
    assert maintenance_alert_value(item) == expected


@asynccontextmanager
async def _no_session():
    yield MagicMock()


async def _bot_list(lang: str) -> str:
    overview = SimpleNamespace(
        printer_name="Farm-1",
        total_print_hours=12.0,
        maintenance_items=[
            SimpleNamespace(
                id=5,
                enabled=True,
                is_due=False,
                is_warning=True,
                maintenance_type_name="Wipe nozzle",
                interval_type="prints",
                count_since_maintenance=9.0,
                count_until_due=1.0,
            ),
            SimpleNamespace(
                id=6,
                enabled=True,
                is_due=False,
                is_warning=False,
                maintenance_type_name="Replace PTFE",
                interval_type="grams",
                count_since_maintenance=1250.4,
                count_until_due=3749.6,
            ),
        ],
    )
    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message.edit_text = AsyncMock()
    with (
        patch.object(maintenance_handlers, "get_language", AsyncMock(return_value=lang)),
        patch.object(maintenance_handlers, "has_perm", return_value=True),
        patch("backend.app.api.routes.maintenance.ensure_default_types", AsyncMock()),
        patch("backend.app.api.routes.maintenance._get_printer_maintenance_internal", AsyncMock(return_value=overview)),
        patch("backend.app.core.database.async_session", _no_session),
    ):
        await maintenance_handlers.cb_maintenance_list(callback, tg_chat=None, printer_id=1)
    return callback.message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_the_bot_lists_a_counted_task_in_english():
    text = await _bot_list("en")
    assert "Prints since last: 9" in text
    assert "Prints until due: 1" in text
    assert "1250 g of filament since last" in text
    assert "3750 g of filament until due" in text


@pytest.mark.asyncio
async def test_the_bot_lists_a_counted_task_in_ukrainian():
    text = await _bot_list("uk")
    assert "Друків з останнього: 9" in text
    assert "Друків до наступного: 1" in text
    assert "1250 г філаменту з останнього" in text
    assert "3750 г філаменту до наступного" in text


@pytest.mark.asyncio
async def test_m294_adds_the_counters_once_and_counts_from_zero(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/m294.db")
    async with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE printers (id INTEGER PRIMARY KEY, name VARCHAR(100))",
            "CREATE TABLE printer_maintenance (id INTEGER PRIMARY KEY, printer_id INTEGER)",
            "CREATE TABLE print_archives (id INTEGER PRIMARY KEY, status VARCHAR(20))",
            "CREATE TABLE downtime_records (id INTEGER PRIMARY KEY, hours_at_end FLOAT)",
        ):
            await conn.exec_driver_sql(ddl)
        await conn.exec_driver_sql("INSERT INTO printers (id, name) VALUES (1, 'X1C')")
        await conn.exec_driver_sql("INSERT INTO printer_maintenance (id, printer_id) VALUES (1, 1)")
        await conn.exec_driver_sql("INSERT INTO print_archives (id, status) VALUES (1, 'completed')")
        await conn.exec_driver_sql("INSERT INTO downtime_records (id, hours_at_end) VALUES (1, 4.5)")
    async with engine.begin() as conn:
        await m294.upgrade(conn)
        await m294.upgrade(conn)  # a re-run (DEBUG=true) must not fail
        printer = (await conn.exec_driver_sql("SELECT print_count, filament_grams_total FROM printers")).one()
        task = (
            await conn.exec_driver_sql("SELECT last_performed_prints, last_performed_grams FROM printer_maintenance")
        ).one()
        archive = (await conn.exec_driver_sql("SELECT printer_counted FROM print_archives")).one()
        record = (await conn.exec_driver_sql("SELECT prints_at_end, grams_at_end FROM downtime_records")).one()
    await engine.dispose()
    assert tuple(printer) == (0, 0)
    assert tuple(task) == (0, 0)
    # An archive from before the upgrade is not counted: the counters count from the upgrade on.
    assert tuple(archive) == (0,)
    assert tuple(record) == (None, None)
    assert (m294.version, m294.name) == (294, "printer_print_counters")


@pytest.mark.asyncio
async def test_m294_leaves_a_database_without_the_tables_alone(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/m294-empty.db")
    async with engine.begin() as conn:
        await m294.upgrade(conn)
        tables = (await conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")).all()
    await engine.dispose()
    assert tables == []
