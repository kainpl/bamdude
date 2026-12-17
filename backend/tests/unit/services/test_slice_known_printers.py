"""The printers a slice plans from are those whose state is known (G01·П1 §4.3).

A printer is known when it is connected, or not connected but this process holds its
client and that client's feed snapshot names a source or a nozzle diameter. A farm whose
printers sleep on a plug between prints slices for the nozzles and spools they had.
``known_printers`` never asks ``is_connected`` or ``get_status``: both may reconnect a
stale client. ``online_printers`` (the «Only loaded filaments» answer) stays connected-only.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services.printer_feed_snapshot import FeedSource, PrinterFeedSnapshot
from backend.app.services.slice_loaded_filaments import has_known_state, known_printers, online_printers


def _snapshot(printer_id, *, sources=(), diameters=None, connected=False):
    return PrinterFeedSnapshot(
        printer_id, "H2D", connected, 1, "", True, True, True, tuple(sources), dict(diameters or {})
    )


def _source(tray=0):
    return FeedSource(id=tray, kind="ams", material="PLA", nozzles=(0,))


class FakeManager:
    """The manager's read-only surface; the reconnecting readers refuse."""

    def __init__(self):
        self.clients: dict[int, tuple[bool, PrinterFeedSnapshot]] = {}

    def peek_status(self, printer_id):
        entry = self.clients.get(printer_id)
        if entry is None:
            return None, None, False
        return SimpleNamespace(connected=entry[0]), 0.0, not entry[0]

    def get_feed_snapshot(self, printer_id):
        entry = self.clients.get(printer_id)
        return entry[1] if entry else _snapshot(printer_id)

    def is_connected(self, printer_id):
        raise AssertionError("known_printers asked is_connected (it may reconnect a stale client)")

    def get_status(self, printer_id):
        raise AssertionError("known_printers asked get_status (it may reconnect a stale client)")


class OnlineManager(FakeManager):
    def is_connected(self, printer_id):
        entry = self.clients.get(printer_id)
        return bool(entry and entry[0])


@pytest.fixture
async def farm(printer_factory):
    plugged_off = await printer_factory(name="plug-off", model="H2D")
    replaced = await printer_factory(name="replaced", model="H2D")
    bare = await printer_factory(name="bare", model="H2D")
    gone = await printer_factory(name="no-client", model="H2D")
    archived = await printer_factory(name="archived", model="H2D", archived=True)
    inactive = await printer_factory(name="inactive", model="H2D", is_active=False)
    manager = FakeManager()
    manager.clients[plugged_off.id] = (False, _snapshot(plugged_off.id, sources=[_source()]))
    manager.clients[replaced.id] = (False, _snapshot(replaced.id))
    manager.clients[bare.id] = (True, _snapshot(bare.id, diameters={0: (0.4,), 1: (0.4,)}, connected=True))
    for printer in (archived, inactive):
        manager.clients[printer.id] = (True, _snapshot(printer.id, sources=[_source()], connected=True))
    return SimpleNamespace(
        plugged_off=plugged_off, replaced=replaced, bare=bare, gone=gone, archived=archived, manager=manager
    )


async def test_a_printer_asleep_on_its_plug_is_known_but_not_online(db_session, farm):
    known = await known_printers(db_session, farm.manager, None)
    assert farm.plugged_off.id in [p.id for p in known]
    online = OnlineManager()
    online.clients = farm.manager.clients
    assert farm.plugged_off.id not in [p.id for p in await online_printers(db_session, online, None)]


async def test_a_replaced_client_not_yet_heard_is_not_known(db_session, farm):
    assert not has_known_state(farm.manager, farm.replaced.id)
    assert farm.replaced.id not in [p.id for p in await known_printers(db_session, farm.manager, None)]


async def test_a_connected_printer_with_nozzles_and_no_spools_is_known(db_session, farm):
    assert has_known_state(farm.manager, farm.bare.id)


async def test_no_client_archived_and_inactive_are_not_read(db_session, farm):
    ids = [p.id for p in await known_printers(db_session, farm.manager, None)]
    assert ids == sorted([farm.plugged_off.id, farm.bare.id])


async def test_the_scope_narrows_and_an_empty_scope_reads_none(db_session, farm):
    assert [p.id for p in await known_printers(db_session, farm.manager, frozenset({farm.bare.id}))] == [farm.bare.id]
    assert await known_printers(db_session, farm.manager, frozenset()) == []
