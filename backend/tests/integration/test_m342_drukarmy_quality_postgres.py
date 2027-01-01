"""m342 on PostgreSQL. The assertions are the SQLite ones."""

import pytest

from backend.tests.integration.test_m342_drukarmy_quality import *  # noqa: F401,F403
from backend.tests.integration.test_m342_drukarmy_quality import old  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]
