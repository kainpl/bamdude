"""The reports module's catalog asks the owner's screen rights, tool by tool."""

from backend.app.mcp_server.contracts import DiagnosticAccess
from backend.app.mcp_server.tools import reports


def grant(*permissions, scope=None):
    return DiagnosticAccess(
        key_id=1,
        owner_id=1,
        permissions=frozenset(permissions),
        is_admin=False,
        printer_ids=scope,
        logs_allowed=False,
        epoch=0,
    )


def test_reports_tools_visible_by_requirements():
    products = grant("products:read")
    assert reports.available(products, "bamdude_list_products")
    assert not reports.available(products, "bamdude_list_prints")
    assert "bamdude_list_prints" not in {tool.name for tool in reports.visible(products)}

    orders_only = grant("orders:read")
    assert reports.available(orders_only, "bamdude_list_dispatch_notes")
    assert not reports.available(grant("printers:read"), "bamdude_list_dispatch_notes")

    prints = grant("printers:read", "archives:read_all", "stats:read")
    assert {"bamdude_list_prints", "bamdude_get_print"} <= {tool.name for tool in reports.visible(prints)}

    everything = sorted({p for required in reports.REQUIREMENTS.values() for p in required})
    scoped = grant(*everything, "customers:read", "stock:read", scope=frozenset({1}))
    for name in reports.SCOPED_KEYS_DENIED:
        assert not reports.available(scoped, name), name
    assert reports.available(scoped, "bamdude_list_prints")


def test_every_tool_has_requirements_and_a_module():
    for tool in reports.TOOLS:
        assert tool.name in reports.REQUIREMENTS or tool.name in reports.ANY_OF, tool.name
        assert tool.name in reports.MODULE_OF, tool.name


def test_reports_map_names_every_tool():
    from backend.app.mcp_server.registry import REPORTS_GUIDE_PATH

    text = REPORTS_GUIDE_PATH.read_text(encoding="utf-8")
    assert len(text.encode()) <= 65536
    missing = [tool.name for tool in reports.TOOLS if tool.name not in text]
    assert missing == []


def test_guide_reports_section():
    from backend.app.mcp_server.registry import GUIDE_PATH, REPORTS_GUIDE_PATH, usage_guide

    # Bytes as served: a checkout's line endings are the file's.
    assert usage_guide("reports") == REPORTS_GUIDE_PATH.read_bytes().decode()
    assert usage_guide() == usage_guide("diagnose") == GUIDE_PATH.read_bytes().decode()
