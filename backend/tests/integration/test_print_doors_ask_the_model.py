"""A file sliced for one model goes to a printer of another only when that printer accepts it (upstream #3843).

Every door that names a printer asks the captured file's model through ``services/printer_model_gate``,
as POST /queue/ always did: the printer runs whatever G-code it is sent, and another model's G-code
drives the toolhead where this one has no room. «Print now», «Reprint» and a print of several copies
did not ask -- the job was accepted and waited in the queue for a printer that could never take it.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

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
    mqtt._client.publish.assert_not_called()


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


def test_the_refusal_is_said_in_one_place():
    """One function decides it, so no door words or judges it on its own."""
    root = Path(__file__).resolve().parents[2] / "app"
    sayers = sorted(
        str(path.relative_to(root)).replace("\\", "/")
        for path in root.rglob("*.py")
        if "cannot be dispatched to a" in path.read_text(encoding="utf-8")
    )
    assert sayers == ["services/printer_model_gate.py"]
