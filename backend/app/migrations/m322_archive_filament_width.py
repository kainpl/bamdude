"""m322: ``print_archives.filament_color`` and ``filament_type`` wide enough for many filaments.

Both are joined lists -- ``#RRGGBB`` by comma, materials by ", " -- and were ``VARCHAR(50)``: seven
colours are 55 characters. SQLite never enforces a width; PostgreSQL refuses the whole write, so a
print of seven or more colours could not be recorded there (upstream b66e6392e, their column is 200).
A file has up to 32 filament slots: 32 colours are 255 characters and 32 materials can be longer
still, so both columns take 500.

Fresh installs get the widths from the model through ``create_all``, and a SQLite -> PostgreSQL move
takes the model's type too; this is the path of a PostgreSQL database that already exists. Widening
a ``VARCHAR`` changes only the catalog: no row is rewritten. SQLite has nothing to change.
"""

from sqlalchemy import text

from backend.app.core.db_dialect import is_postgres

version = 322
name = "archive_filament_width"


async def upgrade(conn):
    if not is_postgres():
        return
    await conn.execute(text("ALTER TABLE print_archives ALTER COLUMN filament_color TYPE VARCHAR(500)"))
    await conn.execute(text("ALTER TABLE print_archives ALTER COLUMN filament_type TYPE VARCHAR(500)"))
