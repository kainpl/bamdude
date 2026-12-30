"""What is sliced of an assembled project, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest

from backend.tests.integration.order_shop import shop, storage  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_slice_reports_the_whole_weight_3764 import sessions  # noqa: F401
from backend.tests.integration.test_sliced_joins_project_products import *  # noqa: F401,F403
from backend.tests.integration.test_sliced_joins_project_products import slices  # noqa: F401

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("sessions"),
]
