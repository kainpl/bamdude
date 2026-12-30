"""From an order to its plan, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from backend.app.core import database
from backend.tests.integration.assembly_bench import bench  # noqa: F401
from backend.tests.integration.order_shop import shop, storage  # noqa: F401
from backend.tests.integration.test_prepare_end_to_end import *  # noqa: F401,F403
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_slice_reports_the_whole_weight_3764 import sessions  # noqa: F401
from backend.tests.integration.test_sliced_joins_project_products import slices  # noqa: F401


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    """The app's own connection hands PostgreSQL its times without a zone; the sign-in needs it."""
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("sessions"),
]
