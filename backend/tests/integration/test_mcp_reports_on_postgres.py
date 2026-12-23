"""The MCP report readers on a disposable PostgreSQL: time buckets, joins and the screens' parity.

Run through test_postgres_scenarios or set DIAGNOSTIC_TEST_POSTGRES_URL for an owned disposable
server. Never point it at a production or shared database.
"""

import pytest

from backend.tests.integration import test_mcp_diagnostics_on_postgres as on_postgres
from backend.tests.integration.test_mcp_diagnostics_on_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_mcp_reports_aggregate import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_catalog import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_customers import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_economics import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_filament import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_maintenance import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_orders import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_prints import *  # noqa: F403
from backend.tests.integration.test_mcp_reports_stock import *  # noqa: F403

# After the star imports, which bring their own module mark: without a server these skip.
pytestmark = [pytest.mark.integration, on_postgres.pytestmark]
