"""«Remove from the library once it has started printing» for queued jobs (N07, upstream #3880).

- ``print_queue.cleanup_library_identity`` and ``auto_queue_items.cleanup_library_identity`` -- the library
  file's incarnation the job's author agreed to remove (the ``LibraryIdentity`` fields, captured when the job
  was queued), never a flag or a path: the dispatch removes that file once the printer accepted the print, if it
  is still that file and the author still may delete it. NULL for every job that exists, so nothing changes on
  upgrade.
"""

from backend.app.migrations.helpers import add_column

version = 315
name = "queue_library_cleanup"


async def upgrade(conn):
    await add_column(conn, "print_queue", "cleanup_library_identity JSON")
    await add_column(conn, "auto_queue_items", "cleanup_library_identity JSON")
