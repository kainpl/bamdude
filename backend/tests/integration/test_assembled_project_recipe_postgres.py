"""An assembled project as a recipe, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest

from backend.tests.integration.test_assembled_project_recipe import *  # noqa: F401,F403
from backend.tests.integration.test_assembled_project_recipe import shop, storage  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
