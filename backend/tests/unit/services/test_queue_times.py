"""One reader for a queue row's print time — the queue response and the farm
forecast must agree on it, so it lives in a service, not in the route."""

from pathlib import Path

from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.services import queue_times
from backend.app.services.queue_source_descriptor import QueueSourceDescriptor


def a_descriptor(path: Path, *, plate_fallback: int | None = None) -> QueueSourceDescriptor:
    return QueueSourceDescriptor(
        path=path,
        format="3mf",
        sha256="c" * 64,
        size_bytes=1,
        display_filename="lamp.gcode.3mf",
        plate_fallback=plate_fallback,
        queue_source_id=4,
    )


def test_archive_time_wins_and_a_plate_overrides_it(monkeypatch, tmp_path):
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed", print_time_seconds=100)
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    assert queue_times.print_time_for_row(archive=archive, library_file=None, plate_id=None) == 100
    # A plate of a multi-plate archive: the cached per-plate reader answers.
    (tmp_path / "a.3mf").write_bytes(b"not a zip")
    monkeypatch.setattr(queue_times, "plate_metadata_cached", lambda path, plate: (250, 0.0, None))
    assert queue_times.print_time_for_row(archive=archive, library_file=None, plate_id=2) == 250


def test_a_library_row_reads_its_metadata_and_its_plate(monkeypatch, tmp_path):
    lib = LibraryFile(
        filename="l.gcode.3mf",
        file_path="l.gcode.3mf",
        file_size=1,
        file_type="gcode",
        file_metadata={"print_time_seconds": 400},
    )
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    assert queue_times.print_time_for_row(archive=None, library_file=lib, plate_id=None) == 400
    (tmp_path / "l.gcode.3mf").write_bytes(b"x")
    monkeypatch.setattr(queue_times, "plate_metadata_cached", lambda path, plate: (90, 0.0, None))
    assert queue_times.print_time_for_row(archive=None, library_file=lib, plate_id=1) == 90


def test_a_missing_file_falls_back_to_the_row_level_estimate(monkeypatch, tmp_path):
    lib = LibraryFile(
        filename="l.gcode.3mf",
        file_path="gone.gcode.3mf",
        file_size=1,
        file_type="gcode",
        file_metadata={"print_time_seconds": 400},
    )
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    assert queue_times.print_time_for_row(archive=None, library_file=lib, plate_id=3) == 400
    assert queue_times.print_time_for_row(archive=None, library_file=None, plate_id=None) is None


def test_a_library_row_reads_its_plate_filaments(monkeypatch, tmp_path):
    lib = LibraryFile(
        filename="l.gcode.3mf",
        file_path="l.gcode.3mf",
        file_size=1,
        file_type="gcode",
        file_metadata={
            "plates": [
                {
                    "index": 1,
                    "filaments": [{"slot_id": 1, "type": "PETG", "color": "#000000", "used_g": 12.5}],
                },
                {"index": 2, "filaments": [{"slot_id": 1, "type": "PLA", "used_g": 3.0}]},
            ]
        },
    )
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    assert [f["type"] for f in queue_times.filaments_for_row(archive=None, library_file=lib, plate_id=2)] == ["PLA"]
    assert [f["type"] for f in queue_times.filaments_for_row(archive=None, library_file=lib, plate_id=None)] == [
        "PETG",
        "PLA",
    ]
    empty = LibraryFile(filename="e", file_path="e", file_size=1, file_type="gcode", file_metadata={})
    assert queue_times.filaments_for_row(archive=None, library_file=empty, plate_id=None) is None


def test_an_archive_row_reads_the_3mf_or_answers_none(monkeypatch, tmp_path):
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed")
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    assert queue_times.filaments_for_row(archive=archive, library_file=None, plate_id=1) is None
    (tmp_path / "a.3mf").write_bytes(b"x")
    monkeypatch.setattr(
        queue_times,
        "extract_filament_usage_from_3mf",
        lambda path, plate: [{"type": "PETG", "used_g": 9.0}],
    )
    assert queue_times.filaments_for_row(archive=archive, library_file=None, plate_id=1) == [
        {"type": "PETG", "used_g": 9.0}
    ]


# --------------------------------------------------------------------------- #
# m173 — the snapshot answers for the card, and the rows are not consulted
# --------------------------------------------------------------------------- #


def test_the_snapshot_outranks_both_rows_for_the_time(monkeypatch, tmp_path):
    """A job that prints a frozen copy is timed from that copy (spec §4, A09).

    The archive row is present here and holds a DIFFERENT estimate on purpose: a
    reader that preferred the row would pass a test where the row is gone and
    still be wrong about which bytes the number describes.
    """
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed", print_time_seconds=100)
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"x")
    monkeypatch.setattr(queue_times, "plate_metadata_cached", lambda path, plate: (777, 3.5, "Textured PEI Plate"))
    assert (
        queue_times.print_time_for_row(
            archive=archive, library_file=None, plate_id=2, descriptor=a_descriptor(snapshot)
        )
        == 777
    )


def test_the_snapshots_plate_metadata_is_read_once_for_the_whole_card(monkeypatch, tmp_path):
    """One tuple, three answers — the same cache the original path has always used."""
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"x")
    monkeypatch.setattr(queue_times, "plate_metadata_cached", lambda path, plate: (60, 12.0, "Cool Plate"))
    assert queue_times.plate_metadata_for_row(plate_id=2, descriptor=a_descriptor(snapshot)) == (
        60,
        12.0,
        "Cool Plate",
    )
    assert queue_times.plate_metadata_for_row(plate_id=2, descriptor=None) == (None, 0.0, None)


def test_a_snapshot_with_no_plate_prediction_falls_back_to_the_rows_own_estimate(monkeypatch, tmp_path):
    """The row's recorded estimate came from the same bytes, so it is not a guess."""
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed", print_time_seconds=100)
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"x")
    monkeypatch.setattr(queue_times, "plate_metadata_cached", lambda path, plate: (None, 0.0, None))
    descriptor = a_descriptor(snapshot)
    assert queue_times.print_time_for_row(archive=archive, library_file=None, plate_id=2, descriptor=descriptor) == 100
    # No row at all: the honest answer is nothing, never an invented number.
    assert queue_times.print_time_for_row(archive=None, library_file=None, plate_id=2, descriptor=descriptor) is None


def test_the_snapshot_uses_the_archive_plate_fallback_when_the_job_names_no_plate(monkeypatch, tmp_path):
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"x")
    seen: list[int | None] = []

    def spy(path, plate):
        seen.append(plate)
        return (11, 0.0, None)

    monkeypatch.setattr(queue_times, "plate_metadata_cached", spy)
    descriptor = a_descriptor(snapshot, plate_fallback=15)
    assert queue_times.print_time_for_row(archive=None, library_file=None, plate_id=None, descriptor=descriptor) == 11
    assert queue_times.print_time_for_row(archive=None, library_file=None, plate_id=2, descriptor=descriptor) == 11
    assert seen == [15, 2]


def test_the_snapshot_answers_the_plate_filaments(monkeypatch, tmp_path):
    lib = LibraryFile(
        filename="l.gcode.3mf",
        file_path="l.gcode.3mf",
        file_size=1,
        file_type="gcode",
        file_metadata={"plates": [{"index": 1, "filaments": [{"slot_id": 1, "type": "PETG", "used_g": 1.0}]}]},
    )
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"x")
    monkeypatch.setattr(
        queue_times, "extract_filament_usage_from_3mf", lambda path, plate: [{"type": "ABS", "used_g": 9.0}]
    )
    assert queue_times.filaments_for_row(
        archive=None, library_file=lib, plate_id=1, descriptor=a_descriptor(snapshot)
    ) == [{"type": "ABS", "used_g": 9.0}]


def test_a_missing_snapshot_object_answers_nothing_and_never_the_original(monkeypatch, tmp_path):
    """S7: a bad spool fails its own job; it never makes a reader open another file."""
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed", print_time_seconds=100)
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    (tmp_path / "a.3mf").write_bytes(b"x")
    calls: list = []
    monkeypatch.setattr(queue_times, "extract_filament_usage_from_3mf", lambda path, plate: calls.append(path) or [])
    gone = a_descriptor(tmp_path / "not-there.3mf")
    assert queue_times.filaments_for_row(archive=archive, library_file=None, plate_id=1, descriptor=gone) is None
    assert calls == []


# --------------------------------------------------------------------------- #
# Review round 1 — M1 (the filament list is cached too) and m2 (never the original)
# --------------------------------------------------------------------------- #


def test_the_snapshots_filaments_are_parsed_once_however_many_rows_ask(monkeypatch, tmp_path):
    """M1: the order page asks this per PENDING ROW, and 20 copies share one blob.

    Before the fix this branch had no cache at all, so a quantity-20 line cost 20
    ZIP opens per request — and for a library-backed row it replaced ZERO I/O.
    """
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"x")
    parses: list[Path] = []
    monkeypatch.setattr(
        queue_times,
        "extract_filament_usage_from_3mf",
        lambda path, plate: parses.append(Path(path)) or [{"slot_id": 1, "type": "PLA", "used_g": 4.0}],
    )
    monkeypatch.setattr(queue_times, "extract_print_time_from_3mf", lambda path, plate: 60)
    monkeypatch.setattr(queue_times, "extract_bed_type_from_3mf", lambda path, plate: "Cool Plate")
    descriptor = a_descriptor(snapshot)

    answers = [
        queue_times.filaments_for_row(archive=None, library_file=None, plate_id=2, descriptor=descriptor)
        for _ in range(3)
    ]

    assert answers == [[{"slot_id": 1, "type": "PLA", "used_g": 4.0}]] * 3
    assert len(parses) == 1, parses
    # And the weight the estimate path reports comes out of the SAME entry, so
    # asking for both costs one parse rather than two.
    assert queue_times.plate_metadata_for_row(plate_id=2, descriptor=descriptor) == (60, 4.0, "Cool Plate")
    assert len(parses) == 1, parses


def test_an_archive_rows_filaments_share_the_same_cache(monkeypatch, tmp_path):
    """The archive branch was the pre-existing exception; one function, one rule."""
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed")
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    (tmp_path / "a.3mf").write_bytes(b"x")
    parses: list[Path] = []
    monkeypatch.setattr(
        queue_times,
        "extract_filament_usage_from_3mf",
        lambda path, plate: parses.append(Path(path)) or [{"type": "PETG", "used_g": 9.0}],
    )
    monkeypatch.setattr(queue_times, "extract_print_time_from_3mf", lambda path, plate: None)
    monkeypatch.setattr(queue_times, "extract_bed_type_from_3mf", lambda path, plate: None)
    for _ in range(3):
        assert queue_times.filaments_for_row(archive=archive, library_file=None, plate_id=1) == [
            {"type": "PETG", "used_g": 9.0}
        ]
    assert len(parses) == 1, parses


def test_a_snapshot_that_says_nothing_never_re_reads_the_original_file(monkeypatch, tmp_path):
    """m2: a card must not describe a job from bytes it is not going to print.

    The blob carries no ``prediction``; the ORIGINAL on disk has been re-sliced and
    now does. The row's recorded COLUMN is a fair fallback — it was read out of the
    bytes the job accepted — but the original's file is not.
    """
    archive = PrintArchive(filename="a", file_path="a.3mf", file_size=1, status="completed", print_time_seconds=100)
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    original = tmp_path / "a.3mf"
    original.write_bytes(b"x")
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"y")

    def per_path(path, plate):
        return (None, 0.0, None) if Path(path) == snapshot else (7200, 99.0, "Textured PEI Plate")

    monkeypatch.setattr(queue_times, "plate_metadata_cached", per_path)
    descriptor = a_descriptor(snapshot)
    assert queue_times.print_time_for_row(archive=archive, library_file=None, plate_id=2, descriptor=descriptor) == 100
    # No row either: nothing is the honest answer, never the stranger's number.
    assert queue_times.print_time_for_row(archive=None, library_file=None, plate_id=2, descriptor=descriptor) is None


def test_a_library_rows_recorded_estimate_is_still_the_fallback_for_a_snapshot_job(monkeypatch, tmp_path):
    lib = LibraryFile(
        filename="l.gcode.3mf",
        file_path="l.gcode.3mf",
        file_size=1,
        file_type="gcode",
        file_metadata={"print_time_seconds": 400},
    )
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    (tmp_path / "l.gcode.3mf").write_bytes(b"x")
    snapshot = tmp_path / "object.3mf"
    snapshot.write_bytes(b"y")
    monkeypatch.setattr(
        queue_times,
        "plate_metadata_cached",
        lambda path, plate: (None, 0.0, None) if Path(path) == snapshot else (7200, 0.0, None),
    )
    assert (
        queue_times.print_time_for_row(archive=None, library_file=lib, plate_id=3, descriptor=a_descriptor(snapshot))
        == 400
    )


def test_a_blank_file_path_is_not_parsed_as_a_zip(monkeypatch, tmp_path):
    """An archive created at print start carries ``file_path=""`` until its 3MF lands.

    An empty path resolves to the DATA DIRECTORY, which stats perfectly well, so the
    guard has to be "a regular file" and not "something is there" — otherwise the
    three parsers each open a directory as a ZIP on every poll (#2573).
    """
    monkeypatch.setattr(queue_times.settings, "base_dir", tmp_path)
    parses: list = []
    monkeypatch.setattr(queue_times, "extract_filament_usage_from_3mf", lambda path, plate: parses.append(path) or [])
    blank = PrintArchive(filename="a", file_path="", file_size=1, status="printing")
    assert queue_times.filaments_for_row(archive=blank, library_file=None, plate_id=1) is None
    # And the directory itself, reached the way a blank path reaches it.
    assert queue_times.plate_filaments_cached(tmp_path, 1) is None
    assert queue_times.plate_metadata_cached(tmp_path, 1) == (None, 0.0, None)
    assert parses == []


# --------------------------------------------------------------------------- #
# The row's picture (m173, spec §4 / A09)
# --------------------------------------------------------------------------- #


def a_3mf_with_pictures(path: Path, plates: dict[int, bytes]) -> Path:
    from backend.tests.fixtures.filament_routing_cases import write_routing_3mf

    return write_routing_3mf(
        path,
        {plate: [{"id": 1, "type": "PLA", "color": "#FF0000", "used_g": "1"}] for plate in plates},
        plate_pngs=plates,
    )


def test_a_legacy_row_has_no_snapshot_picture(tmp_path):
    """``None`` means "ask the original rows", which is what the card did before."""
    queue_times._PLATE_PICTURE_CACHE.clear()
    assert queue_times.plate_picture_for_row(plate_id=1, descriptor=None) is None


def test_the_snapshot_picture_follows_the_jobs_plate(tmp_path):
    queue_times._PLATE_PICTURE_CACHE.clear()
    path = a_3mf_with_pictures(tmp_path / "object.3mf", {2: b"two", 7: b"seven"})
    descriptor = a_descriptor(path)
    assert queue_times.plate_picture_for_row(plate_id=7, descriptor=descriptor) == "Metadata/plate_7.png"
    assert queue_times.plate_picture_for_row(plate_id=2, descriptor=descriptor) == "Metadata/plate_2.png"
    # A plate the file does not render: no picture, never another plate's.
    assert queue_times.plate_picture_for_row(plate_id=9, descriptor=descriptor) is None


def test_the_archive_plate_fallback_names_the_plate_when_the_job_does_not(tmp_path):
    queue_times._PLATE_PICTURE_CACHE.clear()
    path = a_3mf_with_pictures(tmp_path / "object.3mf", {15: b"fifteen"})
    descriptor = a_descriptor(path, plate_fallback=15)
    assert queue_times.plate_picture_for_row(plate_id=None, descriptor=descriptor) == "Metadata/plate_15.png"


def test_a_missing_object_is_no_picture_and_not_an_error(tmp_path):
    queue_times._PLATE_PICTURE_CACHE.clear()
    assert queue_times.plate_picture_for_row(plate_id=1, descriptor=a_descriptor(tmp_path / "gone.3mf")) is None


def test_an_unreadable_object_is_no_picture_and_not_an_error(tmp_path):
    queue_times._PLATE_PICTURE_CACHE.clear()
    broken = tmp_path / "broken.3mf"
    broken.write_bytes(b"not a zip at all")
    assert queue_times.plate_picture_for_row(plate_id=1, descriptor=a_descriptor(broken)) is None


def test_the_answer_is_cached_by_revision_so_a_poll_opens_the_object_once(monkeypatch, tmp_path):
    """A list of fifty rows must not become fifty archive reads (decision 1)."""
    queue_times._PLATE_PICTURE_CACHE.clear()
    path = a_3mf_with_pictures(tmp_path / "object.3mf", {2: b"two"})
    opened: list[str] = []
    real = queue_times.zipfile.ZipFile

    def counting(file, *args, **kwargs):
        opened.append(str(file))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(queue_times.zipfile, "ZipFile", counting)
    descriptor = a_descriptor(path)
    for _ in range(5):
        assert queue_times.plate_picture_for_row(plate_id=2, descriptor=descriptor) == "Metadata/plate_2.png"
    assert len(opened) == 1, opened
    # Another plate of the same object is another question, asked once too.
    for _ in range(3):
        assert queue_times.plate_picture_for_row(plate_id=9, descriptor=descriptor) is None
    assert len(opened) == 2, opened


def test_rewriting_the_file_under_the_key_re_reads_it(tmp_path):
    """The key is the file's own revision, so nothing has to invalidate it."""
    queue_times._PLATE_PICTURE_CACHE.clear()
    path = a_3mf_with_pictures(tmp_path / "object.3mf", {2: b"two"})
    assert queue_times.plate_picture_for_row(plate_id=2, descriptor=a_descriptor(path)) == "Metadata/plate_2.png"
    a_3mf_with_pictures(path, {5: b"five"})
    assert queue_times.plate_picture_for_row(plate_id=2, descriptor=a_descriptor(path)) is None


def test_the_cache_is_bounded(monkeypatch, tmp_path):
    queue_times._PLATE_PICTURE_CACHE.clear()
    monkeypatch.setattr(queue_times, "_PLATE_PICTURE_MAX", 4)
    path = a_3mf_with_pictures(tmp_path / "object.3mf", {2: b"two"})
    for plate in range(20):
        queue_times.plate_picture_for_row(plate_id=plate, descriptor=a_descriptor(path))
    assert len(queue_times._PLATE_PICTURE_CACHE) <= 4


def test_a_rotted_member_is_no_picture_and_not_an_exception(tmp_path):
    """Round 1, M-1: a damaged deflate stream raises ``zlib.error``, which is not
    an ``OSError`` and is not ``BadZipFile`` — and a reader that let it out would
    turn a rotted object into a 500 on a route that promises it never 500s."""
    import zipfile

    queue_times._PLATE_PICTURE_CACHE.clear()
    path = a_3mf_with_pictures(tmp_path / "object.3mf", {2: b"two"})
    rotted = tmp_path / "rotted.3mf"
    # Keep the central directory intact (so the namelist still answers) and
    # destroy the compressed bytes of the member the plate lookup must read.
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(rotted, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info.filename))
    raw = bytearray(rotted.read_bytes())
    offset = raw.index(b"Metadata/slice_info.config") + len("Metadata/slice_info.config")
    raw[offset : offset + 40] = b"\x00" * 40
    rotted.write_bytes(bytes(raw))

    # No plate named, so the reader has to read slice_info to resolve one.
    assert queue_times.plate_picture_for_row(plate_id=None, descriptor=a_descriptor(rotted)) is None


def test_the_filament_pairs_keep_each_material_with_its_colour():
    # upstream #3742: «PLA · Bone White». The badge lists types and colours apart, each
    # once, so the pairs are their own reading of the same filaments: positive usage only,
    # in order, a pair once, and a filament with neither half is no pair.
    filaments = [
        {"type": "PLA", "color": "#FFFFFF", "used_g": 3.0},
        {"type": "PETG", "color": "#FFFFFF", "used_grams": 2},
        {"type": "PLA", "color": "#000000", "used_g": 0},
        {"type": "PLA", "color": "#FFFFFF", "used_g": 1.0},
        {"type": " ", "color": "", "used_g": 1.0},
        {"type": "PLA", "color": None, "used_g": 1.0},
    ]
    assert queue_times.filament_badge(filaments) == ("PLA, PETG", "#FFFFFF")
    assert queue_times.filament_pairs(filaments) == [
        {"type": "PLA", "color": "#FFFFFF"},
        {"type": "PETG", "color": "#FFFFFF"},
        {"type": "PLA", "color": None},
    ]
    assert queue_times.filament_pairs([{"type": "PLA", "color": "#FFFFFF", "used_g": 0}]) is None
    assert queue_times.filament_pairs(None) is None


def a_feed(*sources, connected=True, model="P1S", backup=None, groups=None):
    from backend.app.services.printer_feed_snapshot import PrinterFeedSnapshot

    return PrinterFeedSnapshot(
        1,
        model,
        connected,
        1,
        "r",
        True,
        True,
        True,
        tuple(sources),
        backup_enabled=backup,
        backup_membership=groups or {},
    )


def a_tray(tray_id, material, color):
    from backend.app.services.printer_feed_snapshot import FeedSource

    return FeedSource(id=tray_id, kind="ams", material=material, color=color, reported_material=material)


def a_plan(trays, overrides=(), twins=False):
    return queue_times.TrayPlan(trays=trays, overrides=tuple(overrides), twins=twins)


def a_row(*, routing=None, mapping=None, status="pending", started=False):
    from datetime import datetime
    from types import SimpleNamespace

    return SimpleNamespace(
        filament_routing=routing,
        ams_mapping=mapping,
        use_ams=True,
        status=status,
        started_at=datetime(2026, 12, 21) if started else None,
    )


def an_intent(mode, pins=None, overrides=()):
    from backend.app.services.filament_policy import serialize_policy
    from backend.app.services.filament_routing import RoutingPolicy

    return serialize_policy(RoutingPolicy(mode=mode, physical_pins=pins or {}, filament_overrides=tuple(overrides)))


def a_tray_entry(label, type_=None, color=None, *, mismatch=False, empty=False, backups=(), wanted=None):
    return {
        "label": label,
        "type": type_,
        "color": color,
        "mismatch": mismatch,
        "empty": empty,
        "backups": list(backups),
        "wanted": wanted,
    }


def test_only_a_pinned_row_or_a_sent_one_has_trays_to_name():
    # A row whose routing is automatic keeps the dialog's suggestion in ``ams_mapping``;
    # the dispatcher plans again at the start, so that array names no tray the row will take.
    assert queue_times.row_tray_plan(a_row(routing=an_intent("auto"), mapping="[1, 4]")) is None
    pinned = a_row(routing=an_intent("pinned", {1: {"source_id": 1}, 2: {"source_id": 4}}), mapping="[7, 7]")
    assert queue_times.row_tray_plan(pinned) == a_plan({1: 1, 2: 4}, twins=True)
    # A row written before the intent existed: its mapping is its pin (``queue_policy``), no twins.
    assert queue_times.row_tray_plan(a_row(mapping="[1, -1, 4]")) == a_plan({1: 1, 3: 4})
    # Sent: the mapping the dispatch recorded is the trays it prints from, whatever the intent.
    sent = a_row(routing=an_intent("auto"), mapping="[2, 5]", status="printing", started=True)
    assert queue_times.row_tray_plan(sent) == a_plan({1: 2, 2: 5})
    # A retried row is pending again: the last run's mapping is no plan of the next one.
    retried = a_row(routing=an_intent("auto"), mapping="[2, 5]", started=True)
    assert queue_times.row_tray_plan(retried) is None


def test_a_mapped_filament_names_the_tray_it_takes():
    # The owner's report (2026-12-21): a row pinned to the PETG in A2 still read «PETG · Cyan»,
    # the file's colour, with nothing about the spool it will print from. A mapped slot now
    # carries its tray: the label people read, what the printer holds there, and whether that
    # material may stand in for the file's (routing's own predicate).
    filaments = [
        {"slot_id": 1, "type": "PETG", "color": "#00FFFF", "used_g": 3.0},
        {"slot_id": 2, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0},
        {"slot_id": 3, "type": "PLA", "color": "#000000", "used_g": 1.0},
        {"slot_id": 4, "type": "PLA", "color": "#FF0000", "used_g": 1.0},
    ]
    feed = a_feed(a_tray(1, "PETG", "4A4A4AFF"), a_tray(4, "PETG", "FFFFFFFF"))

    assert queue_times.filament_pairs(filaments, plan=a_plan({1: 1, 2: 4, 4: 2}), snapshot=feed) == [
        {"type": "PETG", "color": "#00FFFF", "tray": a_tray_entry("A2", "PETG", "4A4A4AFF")},
        {
            "type": "PLA",
            "color": "#FFFFFF",
            "tray": a_tray_entry("B1", "PETG", "FFFFFFFF", mismatch=True, wanted="PLA"),
        },
        # Not in the plan: the row names no tray for it.
        {"type": "PLA", "color": "#000000"},
        # A3 reports no filament on a printer that reports its trays.
        {"type": "PLA", "color": "#FF0000", "tray": a_tray_entry("A3", empty=True)},
    ]


def test_a_tray_of_a_printer_not_heard_from_is_named_only():
    # Disconnected, the feed knows nothing: the label is the plan's, the content unknown, never «empty».
    filaments = [{"slot_id": 1, "type": "PETG", "color": "#00FFFF", "used_g": 3.0}]
    for feed in (a_feed(connected=False), None):
        assert queue_times.filament_pairs(filaments, plan=a_plan({1: 1}), snapshot=feed) == [
            {"type": "PETG", "color": "#00FFFF", "tray": a_tray_entry("A2")}
        ]


def test_the_tray_is_judged_against_what_routing_asks_for():
    # An override asks the channel for another material; a support filament the library
    # stored by its base type is the support tray's when the tray's own type says so.
    filaments = [
        {"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0},
        {"slot_id": 2, "type": "PLA", "color": "#000000", "used_g": 1.0},
        {"slot_id": 3, "type": "PLA", "color": "#FF0000", "used_g": 1.0, "tray_info_idx": "GFL99"},
    ]
    feed = a_feed(a_tray(0, "PETG", "FFFFFFFF"), a_tray(1, "PLA-S", "000000FF"), a_tray(2, "PLA-S", "FF0000FF"))
    plan = a_plan({1: 0, 2: 1, 3: 2}, overrides=[{"slot_id": 1, "type": "PETG"}])
    pairs = queue_times.filament_pairs(filaments, plan=plan, snapshot=feed)
    # A known ordinary PLA (its family says so) on a support tray is a mismatch.
    assert [pair["tray"]["mismatch"] for pair in pairs] == [False, False, True]
    assert pairs[2]["tray"]["wanted"] == "PLA"
    # The tray is judged against the override's material, and the hint names that one.
    plan = a_plan({1: 1}, overrides=[{"slot_id": 1, "type": "PETG"}])
    assert queue_times.filament_pairs(filaments[:1], plan=plan, snapshot=feed)[0]["tray"]["wanted"] == "PETG"


def test_an_empty_pinned_tray_names_the_backup_trays_that_may_feed_it():
    # The pinned tray stays what it is – no filament – and the AMS Backup trays of a
    # material routing may take are named as possible feeders, never as the choice:
    # routing also weighs a forced colour, the nozzle and the author's filaments.
    filaments = [{"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0}]
    feed = a_feed(
        a_tray(2, "PLA", "FFFFFFFF"),
        a_tray(3, "PETG", "FFFFFFFF"),
        backup=True,
        groups={1: (1, 2, 3), 2: (1, 2, 3), 3: (1, 2, 3)},
    )
    assert queue_times.filament_pairs(filaments, plan=a_plan({1: 1}, twins=True), snapshot=feed) == [
        {"type": "PLA", "color": "#FFFFFF", "tray": a_tray_entry("A2", empty=True, backups=["A3"])}
    ]
    # A report the printer has not finished says nothing of the tray, nor of who may feed it.
    from dataclasses import replace

    partial = replace(feed, incomplete=True)
    assert queue_times.filament_pairs(filaments, plan=a_plan({1: 1}, twins=True), snapshot=partial)[0][
        "tray"
    ] == a_tray_entry("A2")
    # A row without an intent is held to its own tray: routing takes no twin for it.
    assert queue_times.filament_pairs(filaments, plan=a_plan({1: 1}), snapshot=feed)[0]["tray"] == a_tray_entry(
        "A2", empty=True
    )


def test_a_single_nozzle_printers_external_spool_is_ext():
    filaments = [{"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0}]
    feed = a_feed(a_tray(254, "PLA", "FFFFFFFF"), model="P1P")
    assert queue_times.filament_pairs(filaments, plan=a_plan({1: 254}), snapshot=feed)[0]["tray"]["label"] == "Ext"
    dual = a_feed(a_tray(254, "PLA", "FFFFFFFF"), model="H2D")
    assert queue_times.filament_pairs(filaments, plan=a_plan({1: 254}), snapshot=dual)[0]["tray"]["label"] == "Ext-L"


def test_two_slots_of_one_filament_on_two_trays_are_two_entries():
    filaments = [
        {"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0},
        {"slot_id": 2, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0},
        {"slot_id": 3, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0},
    ]
    feed = a_feed(a_tray(0, "PLA", "FFFFFFFF"), a_tray(1, "PLA", "FFFFFFFF"))
    pairs = queue_times.filament_pairs(filaments, plan=a_plan({1: 0, 2: 1, 3: 1}), snapshot=feed)
    assert [pair["tray"]["label"] for pair in pairs] == ["A1", "A2"]


def test_no_plan_names_no_tray():
    filaments = [{"slot_id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": 1.0}, {"type": "ABS", "used_g": 1.0}]
    feed = a_feed(a_tray(0, "PLA", "FFFFFFFF"))
    assert queue_times.filament_pairs(filaments, plan=None, snapshot=feed) == [
        {"type": "PLA", "color": "#FFFFFF"},
        {"type": "ABS", "color": None},
    ]


def test_one_listing_reads_a_printers_feed_once(monkeypatch):
    from backend.app.services.printer_manager import printer_manager

    calls = []
    monkeypatch.setattr(printer_manager, "get_feed_snapshot", lambda pid: calls.append(pid) or a_feed())
    queue_times._DISPLAY_FEEDS.clear()
    for _ in range(5):
        queue_times.display_feed(7)
    queue_times.display_feed(8)
    assert calls == [7, 8]
    queue_times._DISPLAY_FEEDS.clear()
