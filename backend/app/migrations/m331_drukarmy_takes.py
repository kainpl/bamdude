"""DrukArmy requests taken into the Workshop (spec drukarmy-orders, stage 1).

DrukArmy is the source; these seven tables keep what ties its things to ours:

- ``drukarmy_takes`` -- what a person took and the order made of it. The row is written before
  DrukArmy is asked, so that a lost answer leaves something to look for (``da_id`` NULL, the takes
  the person already had in ``known_ids``), and a partial unique index lets one such intent stand
  per person and request. The row outlives its order, line, product and person: what was taken
  there is still taken, and only DrukArmy ends it. ``press_id`` is the page's number for the press:
  the same one again (its answer never reached the page) is the same take.
- ``drukarmy_products`` / ``_variants`` / ``_files`` -- DrukArmy's product, found by its code, its
  variants by their set of values, its files by when they were made (it gives no number for them).
- ``drukarmy_file_copies`` -- one person's copy of a file in the library: DrukArmy's files are
  never shared between people unasked.
- ``drukarmy_folders`` / ``drukarmy_settings`` -- the folders made for the products, by number,
  and where one person's files go.

``product_parts.print_params`` keeps what the maker says of how a part is printed.

No address, phone or signed link is stored. SQLite runs no foreign key action, so the doors that
delete an order, a line, a product, a part, an option, a group, a library file or a folder clear
the links through the tables' writers.
"""

from backend.app.migrations.helpers import add_column, json_column_type, table_exists

version = 331
name = "drukarmy_takes"


def _tables(sqlite: bool) -> dict[str, str]:
    # AUTOINCREMENT: a reissued number would hand one product's files to another's rows.
    pk = "INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    json = json_column_type()
    return {
        "drukarmy_settings": """
            user_id INTEGER NOT NULL PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            folder_kind VARCHAR(8) NOT NULL,
            folder_id INTEGER REFERENCES library_folders(id) ON DELETE SET NULL
        """,
        "drukarmy_products": f"""
            id {pk},
            code VARCHAR(64) NOT NULL,
            product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
            group_id INTEGER REFERENCES product_variant_groups(id) ON DELETE SET NULL,
            UNIQUE (code)
        """,
        "drukarmy_variants": f"""
            id {pk},
            da_product_id INTEGER NOT NULL REFERENCES drukarmy_products(id) ON DELETE CASCADE,
            set_key VARCHAR(64) NOT NULL,
            options {json},
            option_id INTEGER REFERENCES product_variant_options(id) ON DELETE SET NULL,
            CONSTRAINT uq_drukarmy_variants_set UNIQUE (da_product_id, set_key)
        """,
        "drukarmy_files": f"""
            id {pk},
            da_product_id INTEGER NOT NULL REFERENCES drukarmy_products(id) ON DELETE CASCADE,
            da_created_at {ts} NOT NULL,
            da_name VARCHAR(255) NOT NULL,
            library_name VARCHAR(255) NOT NULL,
            part_id INTEGER REFERENCES product_parts(id) ON DELETE SET NULL,
            printable BOOLEAN NOT NULL,
            counts {json},
            params {json},
            CONSTRAINT uq_drukarmy_files_made UNIQUE (da_product_id, da_created_at, da_name)
        """,
        "drukarmy_file_copies": f"""
            id {pk},
            file_id INTEGER NOT NULL REFERENCES drukarmy_files(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            library_file_id INTEGER REFERENCES library_files(id) ON DELETE SET NULL,
            da_updated_at {ts},
            state VARCHAR(16) NOT NULL,
            error VARCHAR(64),
            CONSTRAINT uq_drukarmy_file_copies_person UNIQUE (file_id, user_id)
        """,
        "drukarmy_folders": f"""
            id {pk},
            root_folder_id INTEGER NOT NULL REFERENCES library_folders(id) ON DELETE CASCADE,
            da_product_id INTEGER NOT NULL REFERENCES drukarmy_products(id) ON DELETE CASCADE,
            da_variant_id INTEGER REFERENCES drukarmy_variants(id) ON DELETE CASCADE,
            folder_id INTEGER NOT NULL REFERENCES library_folders(id) ON DELETE CASCADE
        """,
        "drukarmy_takes": f"""
            id {pk},
            da_id BIGINT,
            request_id BIGINT NOT NULL,
            request_key VARCHAR(255),
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            account_code VARCHAR(64),
            project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
            line_id INTEGER REFERENCES project_lines(id) ON DELETE SET NULL,
            known_ids {json},
            press_id VARCHAR(36),
            asked INTEGER NOT NULL,
            da_state VARCHAR(32),
            reserved INTEGER,
            printed INTEGER,
            shipped INTEGER,
            agreed INTEGER,
            correction INTEGER,
            da_variant_id INTEGER REFERENCES drukarmy_variants(id) ON DELETE SET NULL,
            files {json},
            notes {json},
            read_at {ts},
            created_at {ts} NOT NULL,
            UNIQUE (da_id)
        """,
    }


_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_products_product_id ON drukarmy_products (product_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_files_part_id ON drukarmy_files (part_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_file_copies_library_file_id ON drukarmy_file_copies (library_file_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_folders_place ON drukarmy_folders (root_folder_id, da_product_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_takes_project_id ON drukarmy_takes (project_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_drukarmy_takes_open ON drukarmy_takes (user_id, request_id)"
    " WHERE da_id IS NULL",
)


async def upgrade(conn):
    for table, columns in _tables(conn.dialect.name == "sqlite").items():
        if not await table_exists(conn, table):
            await conn.exec_driver_sql(f"CREATE TABLE {table} ({columns})")
    for index in _INDEXES:
        await conn.exec_driver_sql(index)
    await add_column(conn, "product_parts", f"print_params {json_column_type()}")


async def replay(conn):
    """Repeat-safe: tables, indexes and the column are made only when missing."""
    await upgrade(conn)
