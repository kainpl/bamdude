"""A file sliced for one model goes to a printer of another only when that printer accepts it (upstream #3843).

Every door that puts a captured file on a named printer asks its model through
``services/printer_model_gate``, as POST /queue/ always did: the printer runs whatever G-code it is
sent, and another model's G-code drives the toolhead where this one has no room. «Print now» and
«Reprint» did not ask -- the print was accepted and then failed when it was sent -- and neither did
a print of several copies, which waited in the queue for a printer that would never take them.
"""

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.filament_preflight import preflight_item
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.printer_manager import printer_manager
from backend.app.utils.model_compatibility import model_compatibility
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.test_queue_writers_all_capture import (
    a_callback,
    a_state,
    answered,
    blobs,
    staging_litter,
)

pytestmark = pytest.mark.integration

# BS internal codes, as a 3MF names its printer: N2S = A1, C12 = P1S.
A1, P1S = "N2S", "C12"
REFUSED = "File was sliced for A1 and cannot be dispatched to a P1S printer"


@pytest.fixture
def sessions(test_engine, monkeypatch):
    """The capture publishes in its own transaction: it needs the TEST session factory."""
    from backend.app.core import database

    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    monkeypatch.setattr("backend.app.services.background_dispatch.async_session", factory)
    return factory


async def _printer(db, printer_factory, monkeypatch, model: str):
    printer = await printer_factory(model=model)
    db.add(PrinterQueue(id=printer.id, printer_id=printer.id))
    await db.commit()
    mqtt = BambuMQTTClient("127.0.0.1", "SYNTHETIC", "00000000", model=model)
    mqtt._client = MagicMock()
    mqtt.state.connected = True
    mqtt.state.state = "IDLE"
    mqtt._process_message(
        {
            "print": {
                "command": "push_status",
                "ams": {"ams": []},
                "vt_tray": {"id": 254, "tray_type": "PLA", "tray_color": "0000FF"},
            }
        }
    )
    monkeypatch.setitem(printer_manager._clients, printer.id, mqtt)
    monkeypatch.setitem(printer_manager._models, printer.id, model)
    return printer, mqtt


def _3mf(tmp_path: Path, code: str, name: str) -> Path:
    return write_routing_3mf(
        tmp_path / name, {1: [{"id": 1, "type": "PLA", "color": "#0000FF", "used_g": "1"}]}, model=code
    )


async def _file(db, tmp_path, code: str, name: str) -> LibraryFile:
    path = _3mf(tmp_path, code, name)
    row = LibraryFile(filename=path.name, file_path=str(path), file_size=path.stat().st_size, file_type="gcode")
    db.add(row)
    await db.commit()
    return row


async def _rows(db) -> int:
    return await db.scalar(select(func.count()).select_from(PrintQueueItem))


def _refused(response) -> None:
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == REFUSED


async def test_print_now_refuses_a_file_the_printer_cannot_run(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    printer, mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    a1 = await _file(db_session, tmp_path, A1, "a1.gcode.3mf")

    _refused(await committing_client.post(f"/api/v1/library/files/{a1.id}/print?printer_id={printer.id}"))

    assert await _rows(db_session) == 0
    assert await blobs(db_session) == [] and staging_litter() == []
    mqtt._client.publish.assert_not_called()


async def test_several_copies_are_refused_as_one(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    printer, _mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    a1 = await _file(db_session, tmp_path, A1, "a1.gcode.3mf")

    _refused(
        await committing_client.post(
            f"/api/v1/library/files/{a1.id}/print?printer_id={printer.id}", json={"quantity": 3}
        )
    )

    assert await _rows(db_session) == 0
    assert await blobs(db_session) == [] and staging_litter() == []


async def test_reprint_refuses_an_archive_the_printer_cannot_run(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    printer, mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    path = _3mf(tmp_path, A1, "a1.gcode.3mf")
    archive = PrintArchive(
        printer_id=printer.id,
        filename=path.name,
        print_name="Bracket",
        file_path=path.name,
        file_size=path.stat().st_size,
        status="completed",
    )
    db_session.add(archive)
    await db_session.commit()

    with (
        patch("backend.app.api.routes.archives.settings.base_dir", tmp_path),
        patch("backend.app.services.filament_intake.settings.base_dir", tmp_path),
    ):
        response = await committing_client.post(f"/api/v1/archives/{archive.id}/reprint?printer_id={printer.id}")

    _refused(response)
    assert await _rows(db_session) == 0
    assert await blobs(db_session) == [] and staging_litter() == []
    mqtt._client.publish.assert_not_called()


async def test_a_queued_job_is_not_moved_to_a_printer_that_cannot_run_it(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """The single edit, as a move: the job stays on the printer it was queued for."""
    a1_printer, _ = await _printer(db_session, printer_factory, monkeypatch, "A1")
    p1s_printer, _ = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    a1 = await _file(db_session, tmp_path, A1, "a1.gcode.3mf")
    queued = await committing_client.post("/api/v1/queue/", json={"queue_id": a1_printer.id, "library_file_id": a1.id})
    assert queued.status_code == 200, queued.text
    item_id = queued.json()["id"]

    _refused(await committing_client.patch(f"/api/v1/queue/{item_id}", json={"queue_id": p1s_printer.id}))

    row = await db_session.get(PrintQueueItem, item_id, populate_existing=True)
    assert row.queue_id == a1_printer.id


async def test_a_printer_that_accepts_the_file_takes_it(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """Bambu Studio lists P1S files as compatible with an X1C: only an incompatible pair is refused."""
    assert model_compatibility("P1S", "X1C") == "compatible"
    printer, _mqtt = await _printer(db_session, printer_factory, monkeypatch, "X1C")
    p1s = await _file(db_session, tmp_path, P1S, "p1s.gcode.3mf")

    response = await committing_client.post(
        f"/api/v1/library/files/{p1s.id}/print?printer_id={printer.id}", json={"quantity": 2}
    )

    assert response.status_code == 200, response.text
    assert response.json()["queued_copies"] == 2


async def test_raw_gcode_names_no_model_and_is_not_refused(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    printer, _mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    path = tmp_path / "raw.gcode"
    path.write_text("G28\nG1 X10\n")
    raw = LibraryFile(filename=path.name, file_path=str(path), file_size=path.stat().st_size, file_type="gcode")
    db_session.add(raw)
    await db_session.commit()

    response = await committing_client.post(
        f"/api/v1/library/files/{raw.id}/print?printer_id={printer.id}", json={"quantity": 2}
    )

    assert response.status_code == 200, response.text


async def test_a_row_from_before_is_held_at_dispatch(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    """A row that names such a printer already (written before the doors asked) never reaches it:
    the dispatch preflight refuses it, and the printer queue holds it for a person to move."""
    from backend.app.services import printer_model_gate

    printer, _mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    a1 = await _file(db_session, tmp_path, A1, "a1.gcode.3mf")

    async def asked_nothing(*_args) -> None:  # the doors as they were
        return None

    with monkeypatch.context() as before:
        before.setattr(printer_model_gate, "ensure", asked_nothing)
        queued = await committing_client.post(
            f"/api/v1/library/files/{a1.id}/print?printer_id={printer.id}", json={"quantity": 2}
        )
    assert queued.status_code == 200, queued.text
    row = (await db_session.execute(select(PrintQueueItem))).scalars().first()

    with pytest.raises(RoutingDeferred, match="model_mismatch"):
        await preflight_item(db_session, row, printer.id)


@pytest.mark.parametrize("door", ["library-file", "archive", "next-block", "copy-of-a-job", "next-block-copy"])
async def test_the_queue_add_doors_refuse_it(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, sessions, door
):
    """POST /queue/ and /queue/next-block, with a file, an archive or a copy of a queued job."""
    printer, _mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    a1 = await _file(db_session, tmp_path, A1, "a1.gcode.3mf")
    source: dict = {"library_file_id": a1.id}
    if door == "archive":
        path = _3mf(tmp_path, A1, "a1-archive.gcode.3mf")
        archive = PrintArchive(
            printer_id=printer.id,
            filename=path.name,
            print_name="Bracket",
            file_path=path.name,
            file_size=path.stat().st_size,
            status="completed",
        )
        db_session.add(archive)
        await db_session.commit()
        source = {"archive_id": archive.id}
    elif door.endswith("copy-of-a-job") or door == "next-block-copy":
        a1_printer, _ = await _printer(db_session, printer_factory, monkeypatch, "A1")
        queued = await committing_client.post(
            "/api/v1/queue/", json={"queue_id": a1_printer.id, "library_file_id": a1.id}
        )
        assert queued.status_code == 200, queued.text
        source = {"source_queue_item_id": queued.json()["id"]}
    rows, kept = await _rows(db_session), len(await blobs(db_session))

    with (
        patch("backend.app.api.routes.archives.settings.base_dir", tmp_path),
        patch("backend.app.services.filament_intake.settings.base_dir", tmp_path),
    ):
        if door.startswith("next-block"):
            item = {"queue_id": printer.id, "enqueue_position": "next", **source}
            response = await committing_client.post("/api/v1/queue/next-block", json={"items": [item]})
        else:
            response = await committing_client.post("/api/v1/queue/", json={"queue_id": printer.id, **source})

    _refused(response)
    assert await _rows(db_session) == rows
    assert len(await blobs(db_session)) == kept and staging_litter() == []


@pytest.mark.parametrize("scene", ["library", "queue", "print-now"])
async def test_the_bot_refuses_it_and_says_why(db_session, tmp_path, printer_factory, monkeypatch, sessions, scene):
    """The library scene's «add to queue» and «print now», and the queue scene's confirm, with the
    door's own sentence."""
    from backend.app.services.telegram_handlers.library_scene import cb_library_add_queue, cb_library_print_now
    from backend.app.services.telegram_handlers.queue_scene import cb_qadd_confirm

    printer, mqtt = await _printer(db_session, printer_factory, monkeypatch, "P1S")
    a1 = await _file(db_session, tmp_path, A1, "a1.gcode.3mf")
    state_data = {"file_id": a1.id, "printer_id": printer.id, "file_name": a1.filename, "printer_name": printer.name}
    callback, state = a_callback(), a_state(state_data)

    with (
        patch("backend.app.services.telegram_handlers.start.cmd_start", new=AsyncMock()),
        patch("backend.app.services.telegram_handlers.queue.render_queue", new=AsyncMock()),
    ):
        if scene == "library":
            await cb_library_add_queue(callback, state, tg_chat=None)
        elif scene == "print-now":
            await cb_library_print_now(callback, state, tg_chat=None)
        else:
            await cb_qadd_confirm(callback, state, tg_chat=None)

    assert answered(callback) == REFUSED
    assert await _rows(db_session) == 0
    assert await blobs(db_session) == [] and staging_litter() == []
    mqtt._client.publish.assert_not_called()


# The doors that put a captured file on a named printer, each of which asks the gate.
DOORS = {
    "api/routes/print_queue.py": {"_check_item_model_for_queue"},
    "api/routes/projects.py": {"_enqueue_order_plan"},
    "services/filament_policy_write.py": {"routing_update"},
    "services/queue_add.py": {
        "add_items_to_printer_queue",
        "_add_items_from_queue_source",
        "add_next_block_to_printer_queue",
        "_add_next_block_from_queue_source",
    },
    "services/queue_batch.py": {"claim_printer_for_direct_print", "enqueue_batch_copies"},
    "services/telegram_handlers/library_scene.py": {"cb_library_add_queue"},
    "services/telegram_handlers/queue_scene.py": {"cb_qadd_confirm"},
    "services/virtual_printer/manager.py": {"_enqueue_print_queue"},
}
# The edit routes ask through one helper, which DOORS holds to the gate; each route must call it.
# (``routing_update`` asks again as a backstop, so a route that stopped would not show in a refusal.)
EDIT_ROUTES = {"bulk_update_queue_items", "update_queue_item", "update_batch"}
# Rules that refuse on a compatibility verdict of their own: they judge a model, not a captured
# file on a named printer, and say it in their own words. A refusal is a ``raise`` or a call to a
# function named for refusing, in the body or the plain ``else`` (not an ``elif``) of an ``if`` whose
# test compares with a verdict literal (any of VERDICTS, or a literal tuple, list or set holding one).
# Not seen: a verdict held in a flag or a named constant first, a refusal returned as a value, and a
# second rule inside a function already listed. The version wizard and the order's working plan
# record a mismatch as an issue instead; they refuse nothing here.
OWN_RULES = {
    "api/routes/auto_queue.py": {"_validate_model_update"},  # an AutoQueue job's target model
    "services/auto_queue_add.py": {"add_items_to_auto_queue"},  # the target model of a new AutoQueue job
    "services/auto_queue_eligibility.py": {"find_eligible_printer"},  # AutoQueue's routing by model
    "services/auto_queue_scheduler.py": {"_assign"},  # AutoQueue picking a printer for a model
    "services/order_plan_submission.py": {"claim", "register"},  # an order plan's recipe for a printer
    "services/printer_model_gate.py": {"check"},  # the gate itself
}
VERDICTS = {"incompatible", "exact", "compatible"}
APP = Path(__file__).resolve().parents[2] / "app"


def _walk(visit) -> dict[str, set[str]]:
    """``{module: {function}}`` for every function in which ``visit(node)`` holds for a node."""
    found: dict[str, set[str]] = {}
    for path in APP.rglob("*.py"):
        module = str(path.relative_to(APP)).replace("\\", "/")
        for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and any(visit(node) for node in ast.walk(fn)):
                found.setdefault(module, set()).add(fn.name)
    return found


def _asks_the_gate(node) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "printer_model_gate"
        and node.func.attr in {"check", "ensure"}
    )


def _names_a_verdict(side) -> bool:
    if isinstance(side, ast.Constant):
        return side.value in VERDICTS
    if isinstance(side, ast.Tuple | ast.List | ast.Set):
        return any(isinstance(element, ast.Constant) and element.value in VERDICTS for element in side.elts)
    return False


def _is_refusal(node) -> bool:
    if isinstance(node, ast.Raise):
        return True
    if not isinstance(node, ast.Call):
        return False
    name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
    return "refus" in name.lower() or "reject" in name.lower()


def _refuses_on_a_verdict(node) -> bool:
    if not isinstance(node, ast.If):
        return False
    compares = [c for c in ast.walk(node.test) if isinstance(c, ast.Compare)]
    if not any(_names_a_verdict(side) for c in compares for side in (c.left, *c.comparators)):
        return False
    # An ``elif`` is an ``if`` of its own, judged by its own test.
    plain_else = [] if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If) else node.orelse
    return any(_is_refusal(inner) for stmt in (*node.body, *plain_else) for inner in ast.walk(stmt))


def _calls_the_edit_check(node) -> bool:
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_check_item_model_for_queue"
    )


def test_every_door_asks_the_gate():
    asked = _walk(_asks_the_gate)
    missing = {module: functions - asked.get(module, set()) for module, functions in DOORS.items()}
    assert {module: functions for module, functions in missing.items() if functions} == {}


def test_every_edit_route_asks_its_check():
    asked = _walk(_calls_the_edit_check).get("api/routes/print_queue.py", set())
    assert EDIT_ROUTES - asked == set()


def test_no_other_function_refuses_a_model_on_its_own():
    """A refusal on a compatibility verdict is the gate's, or one of the rules named in OWN_RULES."""
    assert _walk(_refuses_on_a_verdict) == OWN_RULES


def test_the_refusal_is_said_in_one_place():
    sayers = sorted(
        str(path.relative_to(APP)).replace("\\", "/")
        for path in APP.rglob("*.py")
        if "cannot be dispatched to a" in path.read_text(encoding="utf-8")
    )
    assert sayers == ["services/printer_model_gate.py"]
