"""A K-profile row names the rack hotend that measured it (N01 stage C).

On a direct-connected rack (H3C, P3C) Bambu Studio writes, reads and deletes a
K-profile row with ``nozzle_pos`` (``0x10 + addr`` — the dock) and ``nozzle_sn``
(the hotend's serial). It selects a slot's K by filament, diameter and flow
alone — BS62: "firmware keys K/N by nozzle_id (flow type + diameter), not
nozzle_pos_id" (``DevCalib.h:121-123``) — so the two are the row's
**provenance**, never part of its identity: the cache's combo
``(printer, filament, diameter, flow, extruder)`` and its partial unique index
``ux_filament_cali_active`` stay as they are.

``filament_calibration.nozzle_pos`` (INTEGER NULL) and ``nozzle_sn``
(VARCHAR(64) NULL) are added on both backends; every row of every other printer
stays NULL. No data is written: the printer's next table read fills them.
"""

from backend.app.migrations.helpers import add_column

version = 277
name = "kprofile_rack_hotend"

_TABLE = "filament_calibration"


async def upgrade(conn):
    await add_column(conn, _TABLE, "nozzle_pos INTEGER")
    await add_column(conn, _TABLE, "nozzle_sn VARCHAR(64)")


async def replay(conn):
    """Repeat-safe: ``add_column`` skips a column that exists."""
    await upgrade(conn)
