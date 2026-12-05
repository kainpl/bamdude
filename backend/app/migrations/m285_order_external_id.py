"""An order's external ID, and its snapshot on dispatch notes and write-off acts
(spec workshop-variant-order-and-order-external-id, rules 5 and 10).

The ID is the order's number in another system — kept now for a future integration,
shown beside the order's code. It is free text and deliberately not unique: the
integration that reads it will also know its source and decide uniqueness there.

A dispatch note and a write-off act already keep the order's code and name as they
were when the document was made; the external ID joins them, so correcting it on
the order later never rewrites a document that was handed over. Documents made
before this migration had no external ID to record and stay NULL.
"""

from backend.app.migrations.helpers import add_column

version = 285
name = "order_external_id"


async def upgrade(conn):
    await add_column(conn, "projects", "external_id VARCHAR(128)")
    await add_column(conn, "stock_issues", "order_external_id VARCHAR(128)")
    await add_column(conn, "stock_write_offs", "order_external_id VARCHAR(128)")


async def replay(conn):
    """Repeat-safe for DEBUG: ``add_column`` skips a column that exists."""
    await upgrade(conn)
