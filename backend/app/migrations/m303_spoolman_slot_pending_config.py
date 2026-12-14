"""A Spoolman slot assigned while its printer was offline is configured once it is back (upstream #3771).

``spoolman_slot_assignments.pending_config`` -- nothing reached the printer when the spool was
assigned (no client, or a printer not connected, which refuses every publish), so the slot is
configured on the first AMS report that shows it loaded (``main._replay_spoolman_pending_configs``).
The built-in inventory has kept this marker since the fingerprint replay (an assignment with no
fingerprint); the Spoolman ledger had none, so such a slot stayed on whatever the printer held.

A row keeps the marker only while it names the same spool -- the same number AND the same
``spool_registered`` stamp (m266); every writer that puts another spool in the slot writes it
false (``services/spoolman_slot_ledger.UPSERT_SLOT``). Upstream also stores who assigned the spool,
for its cloud preset lookup; our Spoolman path resolves presets without an owner, live or replayed,
so that column is not taken.
"""

from backend.app.migrations.helpers import add_column

version = 303
name = "spoolman_slot_pending_config"


async def upgrade(conn):
    await add_column(conn, "spoolman_slot_assignments", "pending_config BOOLEAN NOT NULL DEFAULT FALSE")
