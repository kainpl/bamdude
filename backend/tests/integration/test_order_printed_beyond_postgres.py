"""What was printed beyond a line, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from backend.app.core.database import _strip_tz_from_params
from backend.tests.integration.test_order_printed_beyond import *  # noqa: F401,F403
from backend.tests.integration.test_order_printed_beyond import shop  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def _dates_as_production_sends_them(test_engine):  # noqa: F811
    """The trash stamps a date with a zone; the application's own engine takes the zone off."""
    event.listen(test_engine.sync_engine, "before_cursor_execute", _strip_tz_from_params, retval=True)
