"""Thin authorization/serialization boundary for the implemented B readers."""

from backend.app.mcp_server.contracts import EmptyInput
from backend.app.mcp_server.tools import Tool
from backend.app.services.farm_diagnostics.access import available, require
from backend.app.services.farm_diagnostics.contracts import (
    EnergyInput,
    InspectInput,
    IssuesInput,
    LogsInput,
    PageInput,
    PeriodInput,
    RecoveryInput,
    TimelineInput,
)

TOOLS = (
    Tool(
        "bamdude_get_period_summary",
        "Print totals of a period, up to 31 days, and per printer.",
        PeriodInput,
    ),
    Tool(
        "bamdude_list_state_issues",
        "List print-state issues: records that disagree about a print.",
        IssuesInput,
    ),
    Tool(
        "bamdude_explain_recovery",
        "Explain a recovery action for one issue, or why it is refused. Executes nothing.",
        RecoveryInput,
    ),
    Tool(
        "bamdude_inspect_energy",
        "One printer's recorded print energy and plug counter samples.",
        EnergyInput,
    ),
    Tool("bamdude_get_farm_overview", "Current state of the printers and their queues.", PageInput),
    Tool(
        "bamdude_inspect_printer",
        "One printer's current state, queue, camera and plugs.",
        InspectInput,
    ),
    Tool(
        "bamdude_get_system_health",
        "State of the local workers and the database pool.",
        EmptyInput,
    ),
    Tool(
        "bamdude_get_print_timeline",
        "Times and recorded events of one print, by archive id.",
        TimelineInput,
    ),
    Tool(
        "bamdude_read_logs",
        "Read the application log, redacted. Unknown secrets may remain.",
        LogsInput,
    ),
)


def visible(access):
    return tuple(tool for tool in TOOLS if available(access, tool.name))


async def read(name, access, args, request_id, *, owner=None):
    from backend.app.core import database
    from backend.app.services.farm_diagnostics.energy import inspect_energy
    from backend.app.services.farm_diagnostics.health import system_health
    from backend.app.services.farm_diagnostics.logs import read_logs
    from backend.app.services.farm_diagnostics.overview import overview
    from backend.app.services.farm_diagnostics.printer import inspect_printer
    from backend.app.services.farm_diagnostics.recovery import explain_recovery, list_state_issues
    from backend.app.services.farm_diagnostics.summary import period_summary
    from backend.app.services.farm_diagnostics.timeline import timeline

    require(access, name)
    if name == "bamdude_get_system_health":
        return await system_health(access, args, request_id)
    if name == "bamdude_read_logs":
        return await read_logs(access, args, request_id, owner)
    async with database.async_session() as db:
        if name == "bamdude_get_period_summary":
            return await period_summary(db, access, args, request_id)
        if name == "bamdude_list_state_issues":
            return await list_state_issues(db, access, args, request_id)
        if name == "bamdude_explain_recovery":
            return await explain_recovery(db, access, args, request_id)
        if name == "bamdude_inspect_energy":
            return await inspect_energy(db, access, args, request_id)
        if name == "bamdude_get_farm_overview":
            return await overview(db, access, args, request_id)
        if name == "bamdude_get_print_timeline":
            return await timeline(db, access, args, request_id)
        return await inspect_printer(db, access, args, request_id)
