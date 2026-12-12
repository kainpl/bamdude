"""A group of people can be limited to some filaments (N52, upstream Bambuddy #3522).

``groups.restrict_filaments`` limits a group's members to the filaments its rules allow:
``filament_rule_mode`` says whether ``filament_rules`` is an allow list (``allow``) or a block
list (``block``), and each rule names a material (``PETG``) or a slicer filament id
(``GFG03``). The rule is read only by ``core/filament_scope``; the router asks it for every
channel and every tray, so a person's job never prints from a spool their group may not use.

No backfill: every existing group is created unrestricted (``restrict_filaments`` false, a
block list with no rules), so an install behaves as before until an administrator limits a
group. The server defaults are the model's, so a fresh install, a migrated and an imported
database carry the same columns.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 292
name = "group_filament_scope"


async def upgrade(conn):
    if not await table_exists(conn, "groups"):
        return
    await add_column(conn, "groups", "restrict_filaments BOOLEAN NOT NULL DEFAULT FALSE")
    await add_column(conn, "groups", "filament_rule_mode VARCHAR(10) NOT NULL DEFAULT 'block'")
    await add_column(conn, "groups", "filament_rules JSON")
