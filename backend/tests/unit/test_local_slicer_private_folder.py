"""The folder the slicing services work in: closed to the computer's other users, whatever lies in its place."""

import logging
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.app.services.local_slicer import generation, private_folder as module
from backend.app.services.local_slicer.private_folder import changeable_by, private_folder

USERS = "S-1-5-32-545"
windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows access lists")


@pytest.fixture
def data(tmp_path):
    """BamDude's data folder as the installer leaves it: every user of the computer may change what is in it."""
    folder = tmp_path / "data"
    folder.mkdir()
    if os.name == "nt":
        subprocess.run(["icacls", str(folder), "/grant", f"*{USERS}:(OI)(CI)M"], check=True, capture_output=True)
    else:
        folder.chmod(0o777)
    return folder


def _open_to_others(path):
    path.mkdir()
    if os.name != "nt":
        path.chmod(0o777)
    return path


def test_a_new_one_is_private_and_is_taken_again(data):
    folder = private_folder(data / "slicer-local")
    assert changeable_by(folder) is None
    (folder / "mine").write_text("kept")
    assert private_folder(folder) == folder
    assert (folder / "mine").read_text() == "kept"


def test_two_slicers_that_start_together_share_it(data, monkeypatch):
    """The second one found the folder just made by the first and gave its slicer up: "Does not start"."""
    together, make = threading.Barrier(2), os.mkdir

    def slowly(path, *mode, **more):
        time.sleep(0.2)
        make(path, *mode, **more)

    monkeypatch.setattr(module.os, "mkdir", slowly)

    def start(_):
        together.wait(5)
        return private_folder(data / "slicer-local")

    with ThreadPoolExecutor(2) as both:
        assert set(both.map(start, range(2))) == {data / "slicer-local"}


def test_one_that_others_may_change_is_set_aside(data, caplog):
    folder = _open_to_others(data / "slicer-local")
    (folder / "theirs").write_text("believe me")
    assert changeable_by(folder)
    with caplog.at_level(logging.WARNING):
        private_folder(folder)
    assert changeable_by(folder) is None
    assert list(folder.iterdir()) == []
    assert "set aside" in caplog.text
    assert [entry.name for entry in data.glob("slicer-local.*/theirs")] == ["theirs"]


def _link(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("inside", [False, True])
def test_a_link_in_its_place_is_never_followed(data, tmp_path, inside):
    valuable = tmp_path / "valuable"
    (valuable / "run" / "folder").mkdir(parents=True)
    root = data / "slicer-local"
    if inside:
        _open_to_others(root)
        _link(root / "run", valuable / "run")
    else:
        _link(root, valuable)
    generation.clear_leftovers(root)
    assert (valuable / "run" / "folder").is_dir()
    assert changeable_by(private_folder(root)) is None


def test_leftovers_are_removed_from_a_private_one(data):
    root = private_folder(data / "slicer-local")
    (root / "run" / "ab12" / "tmp").mkdir(parents=True)
    generation.clear_leftovers(root)
    assert list((root / "run").iterdir()) == []


def test_nothing_is_made_for_who_never_used_it(data):
    generation.clear_leftovers(data / "slicer-local")
    assert list(data.iterdir()) == []


def test_a_folder_that_cannot_be_closed_is_refused(data, monkeypatch):
    monkeypatch.setattr(module, "changeable_by", lambda path: USERS)
    with pytest.raises(OSError, match="cannot be closed"):
        private_folder(data / "slicer-local")


@windows_only
def test_a_right_given_later_is_noticed(data):
    folder = private_folder(data / "slicer-local")
    subprocess.run(["icacls", str(folder), "/grant", f"*{USERS}:(AD)"], check=True, capture_output=True)
    assert changeable_by(folder) == USERS
