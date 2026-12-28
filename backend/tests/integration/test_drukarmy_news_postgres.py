"""What a person is told of their PrintArmy takes, on PostgreSQL: the same cases."""

from __future__ import annotations

import pytest

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.tests.integration.test_drukarmy_news import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_news import (  # noqa: F401
    clock,
    farm,
    kept,
    one_clock,
    takes,
    template,
    ukrainian,
)
from backend.tests.integration.test_drukarmy_sync_postgres import as_the_app_connects  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
