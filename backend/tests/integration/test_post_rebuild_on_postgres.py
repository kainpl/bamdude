"""The post-rebuild dispatch, interrupted-dispatch and tail-journal tests on PostgreSQL.

The same test bodies as their SQLite modules, collected here on independent connections to a
real server (``queue_test_database.test_engine``: a schema of its own per test). The default
suite's in-memory SQLite shares one connection, so a writer that waits on a lock its own
caller holds — a self-wait — silently joins that transaction there and hangs here
(post-rebuild D03/D08, I09, F09). Skipped unless ``DISPATCH_TEST_POSTGRES_URL`` is set; the
harness entry ``test_postgres_scenarios.py::test_post_rebuild_transactions_on_postgres``
sets it.
"""

import os

import pytest

from backend.tests.integration import test_tail_refill_journal as tail_refill_module
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_direct_refusal_row import *  # noqa: F403
from backend.tests.integration.test_dispatch_attempt_outcome import *  # noqa: F403
from backend.tests.integration.test_dispatch_attempt_verdicts import *  # noqa: F403
from backend.tests.integration.test_filament_routing_dispatch import *  # noqa: F403
from backend.tests.integration.test_interrupted_dispatch import *  # noqa: F403
from backend.tests.integration.test_queue_source_failure import *  # noqa: F403
from backend.tests.integration.test_tail_refill_journal import *  # noqa: F403

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("DISPATCH_TEST_POSTGRES_URL"), reason="runs only against PostgreSQL (see the docstring)"
    ),
]


@pytest.fixture(autouse=True)
def _tail_refill_charge_admission(request):
    """The tail-refill tests' own module fixture, which a star import does not bring.

    ``test_tail_refill_journal`` gives every test ``spoolman_charge_admitted`` through its
    ``pytestmark``; collected here under this module's marks they ran without it, so each
    Spoolman charge read the real settings and charged nothing. Those tests get it again,
    and only they (``unit/test_postgres_twins_keep_source_fixtures.py``).
    """
    if request.function.__module__ == tail_refill_module.__name__:
        request.getfixturevalue("spoolman_charge_admitted")
