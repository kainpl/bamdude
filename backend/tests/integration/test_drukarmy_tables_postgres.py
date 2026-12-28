"""DrukArmy's rows on PostgreSQL: the partial unique index, the wide numbers, the deletions where
foreign keys are enforced, and the migration in its dialect. The assertions are the SQLite ones."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from backend.app.core import database
from backend.tests.integration.test_drukarmy_tables import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_tables import taken  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)
