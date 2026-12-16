"""Virtual printer: «Send» goes to the library (#153).

- ``virtual_printers.send_to_library`` -- in the two queue modes, only an upload the slicer prints (an
  upload followed by its own ``project_file`` command) is queued; a Send stays in the library. Off for
  every virtual printer that exists, so nothing changes on upgrade; a virtual printer made after this
  takes it on (the model's default).
"""

from backend.app.migrations.helpers import add_column

version = 314
name = "vp_send_to_library"


async def upgrade(conn):
    await add_column(conn, "virtual_printers", "send_to_library BOOLEAN NOT NULL DEFAULT FALSE")
