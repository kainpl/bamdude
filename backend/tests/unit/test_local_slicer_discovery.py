"""Finding the slicer installed on this computer, and refusing one that another user could replace."""

import os
import subprocess
from pathlib import Path

import pytest

from backend.app.services.local_slicer import discovery, windows_acl
from backend.app.services.local_slicer.discovery import Installed, Missing, Registered, find

windows_only = pytest.mark.skipif(os.name != "nt", reason="the registry and access lists are Windows'")
EVERYONE = "S-1-1-0"
USERS = "S-1-5-32-545"
AUTHENTICATED = "S-1-5-11"


def test_versions_are_compared_by_number():
    assert discovery.version_numbers("02.09.02.65") == (2, 9, 2, 65)
    assert discovery.version_numbers("2.5.0-beta") == (2, 5, 0)
    assert discovery.version_numbers("2.10.0") > discovery.version_numbers("2.9.9")


@pytest.mark.parametrize(
    "icon",
    [r"C:\A\orca-slicer.exe", r'"C:\A\orca-slicer.exe"', r"C:\A\orca-slicer.exe,0", r'"C:\A\orca-slicer.exe",-1'],
)
def test_the_program_is_read_from_every_form_of_an_icon(icon):
    assert str(discovery._program(icon)) == r"C:\A\orca-slicer.exe"


def test_another_system_has_no_installed_slicer(monkeypatch):
    monkeypatch.setattr(discovery, "supported_here", lambda: False)
    assert find("orcaslicer") == Missing("unsupported_here")


@windows_only
class TestFind:
    @pytest.fixture(autouse=True)
    def _trusted(self, monkeypatch):
        monkeypatch.setattr(discovery, "replaceable_by", lambda path: None)

    def _program(self, folder: Path, name: str = "orca-slicer.exe") -> str:
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"program")
        return str(folder / name)

    def test_the_newest_whose_program_is_there(self, tmp_path):
        old = Registered(self._program(tmp_path / "old"), "2.5.4")
        new = Registered(self._program(tmp_path / "new"), "2.10.1")
        gone = Registered(str(tmp_path / "gone" / "orca-slicer.exe"), "3.0.0")
        found = find("orcaslicer", [old, new, gone])
        assert isinstance(found, Installed)
        assert (found.path, found.version) == (Path(new.icon), "2.10.1")

    def test_a_replaced_program_has_another_fingerprint(self, tmp_path):
        entry = Registered(self._program(tmp_path / "a"), "2.5.4")
        before = find("orcaslicer", [entry]).fingerprint
        assert find("orcaslicer", [entry]).fingerprint == before
        # The program is a small file that loads the slicer from the library beside it.
        (Path(entry.icon).parent / "OrcaSlicer.dll").write_bytes(b"another build")
        assert find("orcaslicer", [entry]).fingerprint != before

    def test_what_is_not_the_slicer(self, tmp_path):
        entries = [
            Registered(self._program(tmp_path / "b", "bambu-studio.exe"), "02.09.02.65"),
            Registered(self._program(tmp_path / "c"), "2.5.4/../../x"),
            Registered(r"\\server\share\orca-slicer.exe", "2.5.4"),
            Registered("orca-slicer.exe", "2.5.4"),
            Registered("", "2.5.4"),
        ]
        assert find("orcaslicer", entries) == Missing("not_found")
        assert find("bambu_studio", entries).version == "02.09.02.65"

    def test_too_old(self, tmp_path):
        entry = Registered(self._program(tmp_path / "a"), "1.9.0")
        assert find("orcaslicer", [entry]) == Missing("too_old", Path(entry.icon), "1.9.0")

    def test_a_place_others_can_write_to(self, tmp_path, monkeypatch):
        monkeypatch.setattr(discovery, "replaceable_by", lambda path: USERS)
        entry = Registered(self._program(tmp_path / "a"), "2.5.4")
        assert find("orcaslicer", [entry]) == Missing("unsafe_location", Path(entry.icon), "2.5.4", USERS)


@windows_only
class TestWhoCouldReplaceIt:
    """Real access lists: the program, its folder and one folder above, everything else trusted."""

    @pytest.fixture
    def place(self, tmp_path, monkeypatch):
        above = tmp_path / "above"
        folder = above / "OrcaSlicer"
        folder.mkdir(parents=True)
        program = folder / "orca-slicer.exe"
        program.write_bytes(b"program")
        # Nobody but this account: the test's own folder may lie anywhere.
        for path in (above, folder, program):
            self._icacls(path, "/inheritance:r", "/grant:r", f"*{windows_acl.own_sid()}:F")
        real = windows_acl._grants
        ours = {above, folder, program}
        monkeypatch.setattr(windows_acl, "_grants", lambda p: real(p) if p in ours else (windows_acl._SYSTEM, []))
        yield program
        for path in (above, folder, program):
            self._icacls(path, "/reset")

    @staticmethod
    def _icacls(path: Path, *arguments: str) -> None:
        subprocess.run(["icacls", str(path), *arguments], check=True, capture_output=True)

    def test_nobody(self, place):
        assert windows_acl.replaceable_by(place) is None

    @pytest.mark.parametrize("rights", ["M", "W", "F", "(WD)", "(D)", "(WDAC)", "(WO)"])
    def test_a_right_over_the_program(self, place, rights):
        self._icacls(place, "/grant", f"*{USERS}:{rights}")
        assert windows_acl.replaceable_by(place) == USERS

    def test_a_library_beside_the_program(self, place, monkeypatch):
        library = place.parent / "OrcaSlicer.dll"
        library.write_bytes(b"the slicer itself")
        real = windows_acl._grants
        granted = (windows_acl._SYSTEM, [(USERS, 0x2)])
        monkeypatch.setattr(windows_acl, "_grants", lambda path: granted if path == library else real(path))
        assert windows_acl.replaceable_by(place) == USERS

    def test_reading_and_running_is_harmless(self, place):
        for path in (place, place.parent, place.parent.parent):
            self._icacls(path, "/grant", f"*{EVERYONE}:RX")
        assert windows_acl.replaceable_by(place) is None

    def test_a_file_can_be_put_beside_the_program(self, place):
        self._icacls(place.parent, "/grant", f"*{AUTHENTICATED}:(WD)")
        assert windows_acl.replaceable_by(place) == AUTHENTICATED

    @pytest.mark.parametrize(("rights", "harmful"), [("(AD)", False), ("(WD)", False), ("(DC)", True), ("(D)", True)])
    def test_a_folder_above(self, place, rights, harmful):
        # Every user may add a folder to C:\ itself; only who may take this one away can replace the program.
        self._icacls(place.parent.parent, "/grant", f"*{USERS}:{rights}")
        assert windows_acl.replaceable_by(place) == (USERS if harmful else None)

    def test_what_only_new_files_would_inherit_is_no_grant(self, place):
        self._icacls(place.parent, "/grant", f"*{USERS}:(OI)(CI)(IO)M")
        assert windows_acl.replaceable_by(place) is None

    def test_a_deny_entry_does_not_make_a_grant_harmless(self, place):
        self._icacls(place, "/grant", f"*{EVERYONE}:M")
        self._icacls(place, "/deny", f"*{USERS}:(WD)")
        assert windows_acl.replaceable_by(place) == EVERYONE

    def test_a_foreign_owner(self, place, monkeypatch):
        monkeypatch.setattr(windows_acl, "own_sid", lambda: windows_acl._SYSTEM)
        assert windows_acl.replaceable_by(place).startswith("S-1-5-21-")

    def test_no_access_list_and_one_that_cannot_be_read(self, place, monkeypatch):
        def unreadable(path):
            raise OSError(5, "the access list could not be read", str(path))

        monkeypatch.setattr(windows_acl, "_grants", unreadable)
        assert "could not be read" in windows_acl.replaceable_by(place)

    def test_a_link_on_the_way(self, place, tmp_path):
        link = tmp_path / "link"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(place.parent)], capture_output=True)
        assert made.returncode == 0
        try:
            assert windows_acl.replaceable_by(link / place.name).endswith("is a link")
        finally:
            os.rmdir(link)


@windows_only
def test_windows_own_program_is_trusted():
    # Whoever the tests run as, only the system can change this one.
    assert windows_acl.replaceable_by(Path(os.environ["SYSTEMROOT"]) / "explorer.exe") is None
