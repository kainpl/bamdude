"""A STEP library file keeps the mesh its thumbnail was drawn from (spec step-3d-viewer-mesh r3, §5).

The STEP converter already writes a binary STL for the thumbnail; the preview service now hands it out as the
attempt's optional ``view_mesh`` output, and the library publishes it beside the PNG in the same CAS. The 3D
viewer shows that mesh instead of the original CAD file, which the browser cannot read.

Two nullable columns on ``library_files``:
- ``view_mesh_path`` (VARCHAR 500) — the STL's path relative to the data dir, like ``thumbnail_path``;
- ``view_mesh_identity`` (VARCHAR 100) — ``"<file_hash>|<VIEW_MESH_RECIPE>"``: the source bytes and the
  converter recipe the mesh belongs to. A changed file or recipe makes the mesh stale; the reader predicate
  ``services/library_view_mesh.view_mesh_state`` decides, nothing else.

No data is written: existing STEP files read as ``missing`` until their picture is made again ("Generate
missing" selects them).
"""

from backend.app.migrations.helpers import add_column

version = 279
name = "library_view_mesh"


async def upgrade(conn):
    await add_column(conn, "library_files", "view_mesh_path VARCHAR(500)")
    await add_column(conn, "library_files", "view_mesh_identity VARCHAR(100)")


async def replay(conn):
    """Repeat-safe: ``add_column`` skips a column that exists."""
    await upgrade(conn)
