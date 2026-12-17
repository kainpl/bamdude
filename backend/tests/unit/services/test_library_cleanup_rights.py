"""What a queued job stores for «remove from the library once it has started printing» (N07), and reads back."""

from datetime import datetime
from types import SimpleNamespace

from backend.app.services.library_cleanup_rights import removal_identity, stored_removal
from backend.app.services.library_identity import LibraryIdentity


def _file(**over):
    values = {
        "id": 4,
        "file_path": "files/bracket.gcode.3mf",
        "file_hash": "ab" * 32,
        "created_at": datetime(2026, 12, 17, 10, 0),
        "recovery_identity": "row-4",
        "is_external": False,
    }
    return SimpleNamespace(**(values | over))


def test_a_managed_file_is_stored_as_its_incarnation_and_read_back_as_one():
    row = _file()

    stored = removal_identity(row)

    assert isinstance(stored, dict) and stored["recovery_identity"] == "row-4"
    assert stored_removal(stored) == LibraryIdentity.capture(row)
    assert stored_removal(stored).matches(row)
    # A new version under the same row is not what its author agreed to remove.
    assert not stored_removal(stored).matches(_file(file_hash="cd" * 32))


def test_an_external_file_or_none_stores_nothing():
    assert removal_identity(_file(is_external=True)) is None
    assert removal_identity(None) is None
    assert stored_removal(None) is None
