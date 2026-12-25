"""A multi-colour slice weighs the whole print, not its first filament (upstream #3764).

Sidecar images before version 3 took the grams from the first value of the G-code header's
per-filament list ("; total filament weight [g] : 18.40,18.33"), so a two-colour re-slice gave its
archive, whose weight is the print's own, about half its weight, and the slice's answer the same
half. A library slice kept the same half in its row's metadata, which nothing shows: the library
reads the weight from the file. The produced 3MF's slice_info names every plate's weight; it is read first, and
the slicer service's figure is the fallback for a file that names none.
"""

import zipfile
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.utils.threemf_tools import sliced_weight_grams

pytestmark = pytest.mark.integration

FIRST_FILAMENT_ONLY = 18.40  # what an older sidecar reported for the 36.73 g print below


def sliced_3mf(path: Path, weights: dict[int, str | None]) -> bytes:
    """A sliced 3MF whose slice_info names each plate's weight (``None`` leaves the key out)."""
    root = Element("config")
    for index, weight in weights.items():
        plate = SubElement(root, "plate")
        SubElement(plate, "metadata", key="index", value=str(index))
        if weight is not None:
            SubElement(plate, "metadata", key="weight", value=weight)
        SubElement(plate, "filament", id="1", type="PLA", color="#FF0000", used_g="18.40")
        SubElement(plate, "filament", id="2", type="PLA", color="#00FF00", used_g="18.33")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", tostring(root, encoding="utf-8"))
        for index in weights:
            zf.writestr(f"Metadata/plate_{index}.gcode", f"; plate {index}\n")
    return path.read_bytes()


@pytest.mark.parametrize(
    ("weights", "expected"),
    [
        ({1: "36.73"}, 36.73),
        ({1: "36.73", 2: "10.5"}, 47.23),  # plates sliced one at a time and merged
        ({1: None}, None),
        ({1: "not a number"}, None),
        ({1: "0"}, None),
    ],
    ids=["one-plate", "merged-plates", "no-weight", "malformed", "zero"],
)
def test_the_weight_is_every_plates_own(tmp_path, weights, expected):
    path = tmp_path / "out.gcode.3mf"
    sliced_3mf(path, weights)

    assert sliced_weight_grams(path) == expected


def test_a_file_without_slice_info_names_no_weight(tmp_path):
    path = tmp_path / "source.3mf"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")

    assert sliced_weight_grams(path) is None


@pytest.fixture
def sessions(test_engine, monkeypatch):
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    return factory


class _Request:
    """The slice request as the persisters read it once the slicer is stubbed out."""

    plate = 1
    auto_arrange = auto_orient = False
    copies = 1
    object_rotations = ()

    def model_copy(self, update=None):  # noqa: ARG002
        return self


def _slicer_answering(monkeypatch, content: bytes):
    from backend.app.api.routes import library as library_routes
    from backend.app.services.slicer_api import SliceResult

    async def slicer(db, **_kwargs):
        result = SliceResult(
            content=content, print_time_seconds=60, filament_used_g=FIRST_FILAMENT_ONLY, filament_used_mm=10.0
        )
        return result, False

    async def no_preview(db, content, **_kwargs):
        return content

    monkeypatch.setattr(library_routes, "_run_slicer_with_fallback", slicer)
    monkeypatch.setattr(library_routes, "sliced_preview", no_preview)
    return library_routes


@pytest.mark.parametrize(("weight", "expected"), [("36.73", 36.73), (None, FIRST_FILAMENT_ONLY)])
async def test_a_library_slice_stores_the_files_weight(db_session, tmp_path, monkeypatch, sessions, weight, expected):
    library_routes = _slicer_answering(monkeypatch, sliced_3mf(tmp_path / "out" / "two.gcode.3mf", {1: weight}))

    answer = await library_routes.slice_and_persist(
        db_session,
        model_bytes=b"model",
        model_filename="two-colour.3mf",
        folder_id=None,
        extra_metadata=None,
        request=_Request(),
        current_user_id=None,
    )

    row = await db_session.get(LibraryFile, answer.library_file_id, populate_existing=True)
    assert row.file_metadata["filament_used_g"] == expected
    assert answer.filament_used_g == expected


async def test_a_re_slice_gives_the_archive_the_files_weight(
    db_session, tmp_path, monkeypatch, sessions, archive_factory, printer_factory
):
    library_routes = _slicer_answering(monkeypatch, sliced_3mf(tmp_path / "out" / "re.gcode.3mf", {1: "36.73"}))
    printer = await printer_factory()
    sliced_3mf(settings.base_dir / "archive" / "src" / "two-colour.3mf", {1: "36.73"})
    source = await archive_factory(printer.id, filename="two-colour.3mf", file_path="archive/src/two-colour.3mf")

    answer = await library_routes.slice_and_persist_as_archive(
        db_session,
        model_bytes=b"model",
        model_filename="two-colour.3mf",
        request=_Request(),
        source_archive=source,
        current_user_id=None,
    )

    archive = await db_session.get(PrintArchive, answer.archive_id, populate_existing=True)
    assert archive.filament_used_grams == 36.73
    assert archive.extra_data["filament_used_g"] == 36.73
    assert answer.filament_used_g == 36.73, "the answer tells the weight the archive holds"
