"""N52 §9: the filaments a person may print with are one scope, and the routing rule asks it.

* A group's filament rules are read only through ``core/filament_scope`` — a reader that went to
  the columns would miss the layers (a person's groups, a chat ∩ its person) and the cleaning.
* Every function of the routing rule takes ``filament_scope`` keyword-only and with no default, and
  the dispatch guard's field has none: a new caller that forgot it fails at once instead of
  routing as "every filament".
* The literal "every filament" (``ALL_FILAMENTS``) and "none" are spelled only by the module itself.
* Every function that builds a job row, calls such a builder or writes a column the job's
  requirements or author come from says whom its filaments are judged by (``classification.json``
  ``filament``, C04).
* The door routes capture the writer's credentials, so a key is judged as its owner (C02b).
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path

import pytest

# guard.scan() parses the whole backend: up to a minute on a CI runner, which is the suite's limit for one test.
pytestmark = pytest.mark.timeout(600)

APP = Path(__file__).parents[2] / "app"

_COLUMNS = {"restrict_filaments", "filament_rule_mode", "filament_rules"}
_READERS_ALLOWED = {
    "core/filament_scope.py": "the one reader",
    "models/group.py": "the columns",
}
# A request body's fields of the same names are not the group's columns.
_BODIES = {"data", "body", "payload", "update", "changes"}


def _attribute_base(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _column_readers() -> list[str]:
    out = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        if rel in _READERS_ALLOWED or rel.startswith(("migrations/", "schemas/")):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _COLUMNS:
                if _attribute_base(node.value) not in _BODIES:
                    out.append(f"{rel}:{node.lineno} {ast.unparse(node)}")
    return out


def test_only_the_scope_reads_a_groups_filament_rules():
    offenders = _column_readers()
    assert not offenders, (
        "Read a group's filament rules through core/filament_scope (group_filament_access, "
        "user_filament_scope, chat_filament_scope, …): " + repr(offenders)
    )


def test_the_reader_walk_is_not_vacuous():
    tree = ast.parse((APP / "core/filament_scope.py").read_text(encoding="utf-8"))
    found = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in _COLUMNS}
    assert found == _COLUMNS


def _routing_functions():
    from backend.app.services import (
        auto_queue_scheduler,
        filament_policy_write,
        filament_preflight,
        filament_preview,
        filament_routing,
        offline_feed,
    )

    return {
        "filament_routing.channel_refusal": filament_routing.channel_refusal,
        "filament_routing.source_fits": filament_routing.source_fits,
        "filament_routing.resolve_filament_routing": filament_routing.resolve_filament_routing,
        "filament_routing.filament_refusal": filament_routing.filament_refusal,
        "filament_preview.explain_channels": filament_preview.explain_channels,
        "filament_preview.printer_routing_preview": filament_preview.printer_routing_preview,
        "filament_preview.routing_preview": filament_preview.routing_preview,
        "offline_feed.offline_shortfall": offline_feed.offline_shortfall,
        "filament_preflight.feed_signature": filament_preflight.feed_signature,
        "filament_preflight.revision_for": filament_preflight.revision_for,
        "filament_policy_write.routing_update": filament_policy_write.routing_update,
        "filament_policy_write.prepare_routing": filament_policy_write.prepare_routing,
        "auto_queue_scheduler._feed_moved": auto_queue_scheduler._feed_moved,
    }


@pytest.mark.parametrize("name", sorted(_routing_functions()))
def test_the_routing_rule_takes_the_scope_with_no_default(name):
    parameter = inspect.signature(_routing_functions()[name]).parameters.get("filament_scope")
    assert parameter is not None, f"{name} takes no filament_scope"
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, f"{name}: filament_scope must be keyword-only"
    assert parameter.default is inspect.Parameter.empty, f"{name}: filament_scope must have no default"


def test_the_dispatch_guard_field_has_no_default():
    from backend.app.services.filament_preflight import DispatchRoutingGuard

    field = next(f for f in dataclasses.fields(DispatchRoutingGuard) if f.name == "filament_scope")
    assert field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING


# Where product code may spell the literal scopes, with why. Nowhere yet: the Virtual Printer and the
# wizard's calibration pass ``None`` ("no person") and the background reads the author.
_LITERAL_ALLOWED: dict[str, str] = {
    "core/filament_scope.py": "the module that defines them",
}


def test_no_literal_every_filament_outside_the_module():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        if rel in _LITERAL_ALLOWED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
            if name in {"ALL_FILAMENTS", "NO_FILAMENTS"}:
                offenders.append(f"{rel}:{node.lineno} {name}")
    assert not offenders, (
        "A literal filament scope decides for a person without asking the rule; ask "
        "core/filament_scope (author / writer scope) or add the place to _LITERAL_ALLOWED: " + repr(offenders)
    )


def test_every_job_writer_names_whom_its_filaments_are_judged_by():
    from backend.tests.queue_writers import guard

    missing = guard.filament_judges_missing(guard.scan(), guard.classification())
    assert not missing, (
        "Add a 'filament' field to these entries of backend/tests/queue_writers/classification.json — "
        "'door: <whom>', 'carried: <where the author comes from>' or 'no person: <why>': " + repr(missing)
    )


def test_the_judge_check_is_not_vacuous():
    from backend.tests.queue_writers import guard

    required = guard.filament_judges_required(guard.scan())
    for name in (
        "backend/app/services/auto_queue_add.py::build_auto_queue_rows",
        "backend/app/services/queue_rebalance.py::_write_group",
        "backend/app/services/version_migration.py::_add_for_line",
        "backend/app/services/queue_batch.py::claim_printer_for_direct_print",
        # The edit doors: a setattr whose column the caller names, and a callback handed to apply_edits.
        "backend/app/api/routes/auto_queue.py::update_auto_queue_item",
        "backend/app/api/routes/auto_queue.py::update_auto_queue_batch",
        "backend/app/api/routes/print_queue.py::_set_item_field",
        "backend/app/api/routes/print_queue.py::update_queue_item",
        "backend/app/api/routes/print_queue.py::bulk_update_queue_items",
        "backend/app/api/routes/print_queue.py::update_batch",
    ):
        assert name in required, name


_EDITOR = """
    from backend.app.models.print_queue import PrintQueueItem


    async def set_field(db, item_id, field, value):
        item = await db.get(PrintQueueItem, item_id)
        setattr(item, field, value)


    async def apply_edits(plans, set_field):
        return plans
"""

_DOORS = """
    import backend.app.services.editor as ed
    from backend.app.services import editor
    from backend.app.services.editor import apply_edits, set_field

    alias = set_field


    async def imported(plans):
        await apply_edits(plans, set_field=set_field)


    async def attribute(plans):
        await apply_edits(plans, set_field=editor.set_field)


    async def module_alias(plans):
        await apply_edits(plans, set_field=ed.set_field)


    async def wrapped(plans):
        await apply_edits(plans, set_field=lambda i, f, v: set_field(i, f, v))


    async def aliased(plans):
        await apply_edits(plans, set_field=alias)


    async def not_a_writer(plans):
        await apply_edits(plans, set_field=print)
"""

#: The scanner's target models, at their smallest.
_MODELS = {
    "print_queue.py": ("PrintQueueItem", "print_queue", "plate_id: Mapped[int | None] = mapped_column()"),
    "printer_queue.py": ("PrinterQueue", "printer_queues", "status: Mapped[str] = mapped_column()"),
    "auto_queue.py": ("AutoQueueItem", "auto_queue_items", "status: Mapped[str] = mapped_column()"),
}
_MODEL = """
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class {name}(Base):
    __tablename__ = "{table}"
    id: Mapped[int] = mapped_column(primary_key=True)
    {column}
"""


def test_a_writer_handed_on_from_another_module_is_asked_about(tmp_path):
    """r2 F3: an edit door outside the writer's module (a bot scene, an MCP tool) hands the writer on
    by an imported name, a module's attribute, a lambda or an alias — each must say whom it judges."""
    import textwrap

    from backend.tests.queue_writers import guard

    app = tmp_path / "backend" / "app"
    (app / "models").mkdir(parents=True)
    (app / "services").mkdir()
    for file, (name, table, column) in _MODELS.items():
        (app / "models" / file).write_text(_MODEL.format(name=name, table=table, column=column), encoding="utf-8")
    (app / "services" / "editor.py").write_text(textwrap.dedent(_EDITOR), encoding="utf-8")
    (app / "services" / "doors.py").write_text(textwrap.dedent(_DOORS), encoding="utf-8")

    required = guard.filament_judges_required(guard.scan_of(app, {}))

    doors = "backend/app/services/doors.py::"
    assert "backend/app/services/editor.py::set_field" in required
    for name in ("imported", "attribute", "module_alias", "wrapped", "aliased"):
        assert doors + name in required, name
    assert doors + "not_a_writer" not in required


def test_the_callback_passers_are_current():
    from backend.tests.queue_writers import guard

    stale = guard.filament_passers_stale(guard.scan(), guard.classification())
    assert not stale, (
        "Remove these from _filament_callback_passers in classification.json, or move their 'filament' "
        "to their own entry: " + repr(stale)
    )


# The door routes of spec §6.3 and the dialog's verdicts (§6.5): each captures the writer's
# credentials (a key is its owner), or the authority its order plan carries.
_DOOR_ROUTES = {
    "api/routes/print_queue.py": (
        "add_to_queue",
        "add_next_block_to_queue",
        "update_queue_item",
        "bulk_update_queue_items",
        "update_batch",
        "clone_item_endpoint",
        "clone_batch_endpoint",
    ),
    "api/routes/auto_queue.py": (
        "add_to_auto_queue",
        "update_auto_queue_item",
        "update_auto_queue_batch",
        "preview_routing",
        "preview_printer_routing",
    ),
    "api/routes/library.py": ("print_library_file",),
    "api/routes/archives.py": ("reprint_archive",),
    "api/routes/projects.py": ("enqueue_order_plan", "act_plan_submission"),
}
_CAPTURES = {"capture_request_authority", "capture"}


@pytest.mark.parametrize(
    ("rel", "route"), [(rel, route) for rel, routes in sorted(_DOOR_ROUTES.items()) for route in routes]
)
def test_a_door_route_captures_its_writer(rel, route):
    tree = ast.parse((APP / rel).read_text(encoding="utf-8"))
    fn = next(
        (n for n in tree.body if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == route), None
    )
    assert fn is not None, f"{rel}::{route} is gone; update _DOOR_ROUTES"
    arguments = fn.args.args + fn.args.kwonlyargs
    takes_credentials = any(
        a.annotation is not None and "RequestCredentials" in ast.unparse(a.annotation) for a in arguments
    )
    captures = any(
        isinstance(n, ast.Call)
        and isinstance(n.func, (ast.Name, ast.Attribute))
        and ((n.func.id if isinstance(n.func, ast.Name) else n.func.attr) in _CAPTURES)
        for n in ast.walk(fn)
    )
    assert takes_credentials or captures, (
        f"{rel}::{route} judges a writer's filaments: take RequestCredentials (a key is its owner, C02b)"
    )
