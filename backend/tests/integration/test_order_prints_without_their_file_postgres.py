"""Prints whose file is taken out of its product after the order took goods of them, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest

from backend.tests.integration.test_order_left_over_postgres import _dates_as_production_sends_them  # noqa: F401
from backend.tests.integration.test_order_prints_without_their_file import *  # noqa: F401,F403
from backend.tests.integration.test_order_prints_without_their_file import Shop, shop  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
