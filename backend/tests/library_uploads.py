"""An upload's bytes in a staging file -- how every door hands an upload to ``store_library_upload``."""

from __future__ import annotations

from pathlib import Path


def staged_upload(content: bytes) -> Path:
    """Write ``content`` to a fresh staging file (outside library storage) and return its path.

    The ingest moves the file into the library; a refused upload leaves it in the staging folder, as a door's
    ``staging()`` block would remove it -- the test's data dir is thrown away with it.
    """
    from backend.app.services.model_import import new_staging_file

    path = new_staging_file()
    path.write_bytes(content)
    return path
