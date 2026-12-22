"""A printer's own load in its staggered-start groups (spec stagger-printer-load, 2026-12-22).

A group's limit counts the sum of its heating printers' loads, not the printers. The number comes
from ``printers.stagger_load``, else from the model's entry in the setting ``stagger_model_loads``,
else from ``stagger_default_load`` (1). Nullable with no default and no seed: NULL inherits, so
every farm keeps the count it had before this migration. Its one reader is
``services/stagger_groups.StaggerGroupResolver.load_for``.
"""

from backend.app.migrations.helpers import add_column

version = 320
name = "printer_stagger_load"


async def upgrade(conn):
    await add_column(conn, "printers", "stagger_load INTEGER")
