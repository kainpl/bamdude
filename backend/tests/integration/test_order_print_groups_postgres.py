"""The groups of an order's line, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest

from backend.tests.integration.test_order_print_groups import *  # noqa: F401,F403
from backend.tests.integration.test_order_print_groups import shop, storage  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
