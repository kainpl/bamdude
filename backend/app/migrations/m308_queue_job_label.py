"""A queue job's own label, such as an order number (upstream #3847, G02 N08).

- ``print_queue.label`` and ``auto_queue_items.label`` -- an optional free text of up to 100
  characters a person gives a job to tell it apart from other jobs of the same file. It is set
  in the print dialog, changed in Edit or on many jobs at once, kept by every copy of the job
  (clone, the AutoQueue's promotion, a transfer, a return) and written as the note of the print
  the job starts, so the archive search finds that print by it.

It stands beside the Workshop's order link, never in its place: nothing routes, counts or
files by it. Nullable, no default -- the rows that exist have none.
"""

from backend.app.migrations.helpers import add_column

version = 308
name = "queue_job_label"


async def upgrade(conn):
    await add_column(conn, "print_queue", "label VARCHAR(100)")
    await add_column(conn, "auto_queue_items", "label VARCHAR(100)")
