"""A library file keeps its previous version; a queued job is counted by its own bytes (spec library-file-new-version r3).

``library_file_versions`` — at most one row per file (UNIQUE ``library_file_id``): the previous version's hash,
size, type, metadata, the path of its bytes (NULL when only the metadata survived — a share file rewritten behind
BamDude's back), the plate pairs old → new and where the version came from (``upload``, ``makerworld``, ``scan``,
``revert``). The foreign key carries no ``ON DELETE`` rule: a file's deletion removes the row through the
content-delete plan, never through the database.

``queue_sources.plate_metadata`` + ``metadata_version`` — the captured file's metadata as the library extractor
reads it, so the plan counts a queued job by what it will print rather than by the file's current slice. NULL
until described; existing sources are described in the background after start.

``products.version_notice`` — a mark that a new version changed the product's parts without the operator's word or
left a plate unpaired; the operator clears it.

Tables and columns are named here: an ORM model would bring today's columns into a step of the chain where they
may not exist. No data is written.
"""

from backend.app.migrations.helpers import add_column, json_column_type, table_exists

version = 281
name = "library_file_versions"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    json = "TEXT" if sqlite else json_column_type()

    if not await table_exists(conn, "library_file_versions"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE library_file_versions (
                id {pk},
                library_file_id INTEGER NOT NULL REFERENCES library_files (id),
                file_hash VARCHAR(64) NOT NULL,
                file_size INTEGER NOT NULL,
                file_type VARCHAR(20),
                relative_path VARCHAR(500),
                file_metadata {json},
                plate_pairs {json},
                origin VARCHAR(16) NOT NULL,
                created_at {ts} NOT NULL DEFAULT CURRENT_TIMESTAMP,
                created_by_id INTEGER REFERENCES users (id) ON DELETE SET NULL,
                CONSTRAINT uq_library_file_versions_library_file_id UNIQUE (library_file_id),
                CONSTRAINT ck_library_file_versions_origin CHECK (origin IN ('upload', 'makerworld', 'scan', 'revert'))
            )
            """
        )
    await add_column(conn, "queue_sources", f"plate_metadata {json}")
    await add_column(conn, "queue_sources", "metadata_version INTEGER")
    await add_column(conn, "products", f"version_notice {json}")


async def replay(conn):
    """Repeat-safe: the table is created once and ``add_column`` skips a column that exists."""
    await upgrade(conn)
