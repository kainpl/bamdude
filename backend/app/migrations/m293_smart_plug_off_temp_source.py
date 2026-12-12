"""What a smart plug's temperature-based auto-off waits for (upstream Bambuddy #3464).

Temperature mode used to wait only for the nozzle. The bed holds its heat long after the nozzle
has cooled, so a plug that cut the power on the nozzle alone dropped the printer before the bed
was cool enough to take the print off, and before the bed-cooled notification was sent.
``off_temp_source`` names what has to cool (``nozzle`` or ``bed``), and the bed has its own
threshold, ``off_bed_temp_threshold``: nozzle and bed values are far apart.

``off_temp_source VARCHAR(20) NOT NULL DEFAULT 'nozzle'`` and
``off_bed_temp_threshold INTEGER NOT NULL DEFAULT 35``: an existing plug keeps waiting for the
nozzle, as it did, and the server defaults are the model's, so a fresh install, a migrated and an
imported database carry the same columns.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 293
name = "smart_plug_off_temp_source"


async def upgrade(conn):
    if not await table_exists(conn, "smart_plugs"):
        return
    await add_column(conn, "smart_plugs", "off_temp_source VARCHAR(20) NOT NULL DEFAULT 'nozzle'")
    await add_column(conn, "smart_plugs", "off_bed_temp_threshold INTEGER NOT NULL DEFAULT 35")
