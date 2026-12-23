"""The figures of ``GET /system/info`` that the Information page puts side by side.

«7 of 9 printers connected» stands over a table of the farm's printers, so both of its numbers and the
connected list count the printers that table shows: an archived printer is in none of them, not even while a
client of it is still connected (``POST /printers/{id}/connect`` accepts one).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.api.routes import system as system_routes
from backend.app.services.printer_manager import printer_manager

pytestmark = pytest.mark.integration


def _connected(state: str = "IDLE"):
    return SimpleNamespace(state=SimpleNamespace(connected=True, state=state))


async def test_an_archived_printer_is_in_no_printer_figure(async_client, printer_factory, monkeypatch):
    kept = await printer_factory(name="Kept")
    offline = await printer_factory(name="Offline")
    archived = await printer_factory(name="Archived", archived=True)
    monkeypatch.setattr(printer_manager, "_clients", {kept.id: _connected(), archived.id: _connected()})

    info = (await async_client.get("/api/v1/system/info")).json()

    assert offline.id not in {p["id"] for p in info["printers"]["connected_list"]}
    assert [p["id"] for p in info["printers"]["connected_list"]] == [kept.id]
    assert info["printers"]["connected"] == 1
    assert info["printers"]["total"] == 2
    assert info["database"]["printers"] == 2


@pytest.mark.parametrize("physical", [6, None])
async def test_the_processor_names_physical_cores_apart_from_threads(async_client, monkeypatch, physical):
    monkeypatch.setattr(system_routes.psutil, "cpu_count", lambda logical=True: 12 if logical else physical)

    cpu = (await async_client.get("/api/v1/system/info")).json()["cpu"]

    assert cpu["count"] == physical  # None: the system does not know, and the page then shows the threads alone
    assert cpu["count_logical"] == 12
