"""No part is on the books twice, on PostgreSQL: the same walks."""

from __future__ import annotations

import pytest

from backend.tests.integration.test_order_parts_are_counted_once import *  # noqa: F401,F403
from backend.tests.integration.test_order_parts_are_counted_once import shop  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
