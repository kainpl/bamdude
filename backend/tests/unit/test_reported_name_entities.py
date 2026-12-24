"""A title with ``&`` reaches the printer's report entity-encoded; the card and the archive carry it plain
(upstream #4024). The file is found by the plain name, and the print is still recognised as itself."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.main import _name_after_plate_reject
from backend.app.services.archive_download import build_filename_candidates
from backend.app.services.print_reconciliation import _name_matches_subtask_exact
from backend.app.utils.filename import unescape_markup


@pytest.mark.parametrize(
    ("reported", "plain"),
    [
        ("HP &amp;amp; MP", "HP & MP"),
        ("a &lt;b&gt;", "a <b>"),
        ("AT&T", "AT&T"),
        ("Lamp", "Lamp"),
        ("nuts&notches", "nuts&notches"),
        ("R&#38;D", "R&D"),
        ("", ""),
    ],
)
def test_every_layer_is_decoded(reported, plain):
    assert unescape_markup(reported) == plain


def test_the_plain_name_is_looked_for_after_the_reported_one():
    names = build_filename_candidates("HP &amp; MP", "/data/Metadata/plate_1.gcode")
    assert names[0] == "HP &amp; MP.gcode.3mf"
    assert {"HP & MP.gcode.3mf", "HP & MP.3mf", "HP_&_MP.gcode.3mf"} <= set(names)
    assert len(names) == len(set(names))
    assert "&" not in "".join(build_filename_candidates("Lamp", None))


def test_the_archive_is_titled_plainly():
    assert _name_after_plate_reject("HP &amp; MP", None, None) == "HP & MP"


def test_a_running_print_is_recognised_by_its_plain_title():
    archive = SimpleNamespace(print_name="HP & MP", filename="/data/Metadata/plate_1.gcode", extra_data={})
    assert _name_matches_subtask_exact(archive, "HP &amp; MP")
    assert not _name_matches_subtask_exact(archive, "HP &amp; MQ")


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["HP & MP", "HP &amp; MP"])  # rows stored before kept the reported spelling
async def test_the_picture_of_a_print_is_found_by_the_reported_title(
    db_session, printer_factory, tmp_path, monkeypatch, title
):
    from backend.app.core.config import settings
    from backend.app.models.archive import PrintArchive
    from backend.app.services.archive import find_archive_for_sd_file

    monkeypatch.setattr(settings, "base_dir", tmp_path)
    (tmp_path / "x.3mf").write_bytes(b"PK")
    printer = await printer_factory()
    row = PrintArchive(
        printer_id=printer.id,
        filename="/data/Metadata/plate_1.gcode",
        file_path="x.3mf",
        file_size=1,
        print_name=title,
        status="printing",
    )
    db_session.add(row)
    await db_session.commit()
    found = await find_archive_for_sd_file(db_session, printer.id, "HP &amp; MP", as_subtask=True)
    assert found is not None and found.id == row.id
