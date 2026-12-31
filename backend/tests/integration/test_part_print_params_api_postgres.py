"""Print parameters typed in the part's window, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest

from backend.tests.integration.test_part_print_params_api import *  # noqa: F401,F403
from backend.tests.integration.test_part_print_params_api import api  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
