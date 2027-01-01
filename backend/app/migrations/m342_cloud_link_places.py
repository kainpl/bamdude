"""Places in a BamDude Cloud package (spec cloud-plans, §4): what the farm remembers about them.

The portal counts printers opened from afar by their serial. ``cloud_link`` keeps when a person agreed to send
the numbers, and the portal's last answer about the places; ``cloud_link_printers`` keeps the number a printer
has answered under, and what the portal said of that printer.

All of it is empty for a farm paired before this: nobody has agreed yet, and with no answer about places the
farm shows everything a person has opened, as it did.
"""

from backend.app.migrations.helpers import add_column, json_column_type

version = 342
name = "cloud_link_places"


async def upgrade(conn):
    await add_column(conn, "cloud_link", "serials_agreed_at DATETIME")
    await add_column(conn, "cloud_link", "slots_at DATETIME")
    await add_column(conn, "cloud_link", f"places {json_column_type()}")
    await add_column(conn, "cloud_link_printers", "proven_serial VARCHAR(50)")
    await add_column(conn, "cloud_link_printers", "slot VARCHAR(32)")
