"""Another transaction can write the dispatch note while the carrier answers."""

import pytest
from sqlalchemy import event, select

import backend.app.main  # noqa: F401
from backend.app.core import database, db_dialect
from backend.app.models.stock_issue import StockIssue
from backend.tests.integration.test_np_booking import test_no_retry_after_timeout as check_booking
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.mark.parametrize("outcome", ["success", "unknown", "refused"])
async def test_note_not_locked_during_carrier_call(test_engine, committing_client, db_session, monkeypatch, outcome):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)

    async def another_writer(issue_id):
        async with test_engine.begin() as connection:
            note = select(StockIssue.id).where(StockIssue.id == issue_id).with_for_update(nowait=True)
            assert await connection.scalar(note) == issue_id

    await check_booking(committing_client, db_session, monkeypatch, outcome, another_writer)
