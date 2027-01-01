"""What of a test print goes next (spec drukarmy-quality, §1 and §2)."""

from __future__ import annotations

import pytest

from backend.app.services.drukarmy_reading import Check, CheckFile
from backend.app.services.drukarmy_sampling import (
    File,
    Pressed,
    Step,
    arrived,
    at_least,
    fresh_words,
    minutes,
    next_step,
)

NEW = Pressed(rejected_then=False, known=frozenset(), fields_there=False, unanswered=False)
WRITTEN = NEW._replace(fields_there=True)
ONE, TWO = File(1, "one.jpg", False, "ready", False), File(2, "two.jpg", False, "ready", False)
VIDEO = File(3, "v.mp4", True, "ready", False)


def there(*names: str, passed: bool = False) -> Check:
    """What is at PrintArmy: a file is numbered by its place, and named as it came."""
    files = tuple(CheckFile(number, name, name.endswith("mp4")) for number, name in enumerate(names, 11))
    return Check(files, passed, (), None, None, None, False)


def step(pressed: Pressed = WRITTEN, files=(ONE, TWO), check: Check | None = None, **how) -> Step:
    return next_step(pressed, files, check or there(), **{"state": "application", "order_active": True, **how})


def test_a_whole_sample_step_by_step():
    files = [TWO, ONE, VIDEO]
    assert step(NEW, files) == Step("fields")
    names: list[str] = []
    for file in (VIDEO, ONE, TWO):  # the video first, then the photos by their number
        assert step(files=files, check=there(*names)) == Step("file", file=file.id)
        names.append(file.name)
    assert step(files=files, check=there(*names)) == Step("there")


@pytest.mark.parametrize("state", ["application", "accepted", "rejected", "cancelled", "fulfilled", "gone"])
def test_what_is_all_there_is_there_whatever_became_of_the_take(state):
    check = there("one.jpg", "two.jpg")
    assert step(check=check, state=state, order_active=False) == Step("there")
    assert step(NEW, check=check).what == "fields"


@pytest.mark.parametrize("state", ["cancelled", "fulfilled", "gone"])
def test_a_take_that_is_over_ends_it(state):
    assert step(state=state, order_active=False) == Step("end", why="over")


@pytest.mark.parametrize("state", ["application", "accepted", "rejected"])
def test_a_closed_order_ends_it(state):
    assert step(state=state, order_active=False) == Step("end", why="closed")


@pytest.mark.parametrize("unanswered", [False, True])
def test_accepted_ends_it_with_the_last_photo_left(unanswered):
    """One more photo would send the take back to its curator, and take the passed check away."""
    pressed = WRITTEN._replace(unanswered=unanswered)
    assert step(pressed, check=there("one.jpg"), state="accepted") == Step("end", why="accepted")


def test_a_returned_take_gets_its_new_sample():
    pressed = WRITTEN._replace(rejected_then=True, known=frozenset({11, 12}))
    old = there("old1.jpg", "old2.jpg")
    assert step(pressed, check=old, state="rejected") == Step("file", file=1)
    assert step(pressed._replace(fields_there=False), check=old, state="rejected") == Step("fields")


def test_a_file_that_lay_there_already_is_not_an_answer():
    """One of a sample that was given up got there all the same: it is not sent twice, and the rest goes."""
    pressed = WRITTEN._replace(rejected_then=True, known=frozenset({11}))
    assert step(pressed, check=there("one.jpg"), state="rejected") == Step("file", file=2)


def test_a_site_photo_since_the_press_ends_it():
    """Somebody handed the same kit in on the site, and it was returned as well."""
    pressed = WRITTEN._replace(rejected_then=True, known=frozenset({11}))
    assert step(pressed, check=there("old1.jpg", "new.jpg"), state="rejected") == Step("end", why="rejected")


def test_the_curator_returned_it_in_the_middle():
    for pressed in (WRITTEN, WRITTEN._replace(rejected_then=True)):
        assert step(pressed, check=there("one.jpg"), state="rejected") == Step("end", why="rejected")
    assert step(check=there(), state="rejected") == Step("end", why="rejected")  # it was not returned at the press
    # A file that was there, and was deleted on the site since.
    gone = [ONE._replace(arrived=True), TWO]
    assert step(WRITTEN._replace(rejected_then=True), gone, state="rejected") == Step("end", why="rejected")


def test_a_file_on_its_way_is_waited_for():
    """It may still come there, and then it opens the take again."""
    pressed = WRITTEN._replace(unanswered=True)
    assert step(pressed._replace(rejected_then=True), state="rejected") == Step("wait")
    assert step(pressed, state="rejected") == Step("wait")
    assert step(pressed) == Step("wait")
    assert step(pressed._replace(fields_there=False)) == Step("wait")


@pytest.mark.parametrize("pressed", [NEW, WRITTEN])
def test_nothing_goes_while_the_video_is_processed(pressed):
    files = [ONE, TWO, VIDEO._replace(state="processing")]
    assert step(pressed, files) == Step("wait")
    files[2] = VIDEO._replace(state="failed")
    assert step(pressed, files) == Step("failed", file=3)
    assert step(pressed, files, state="accepted") == Step("end", why="accepted")


def test_a_file_that_was_deleted_there_is_not_sent_again():
    files = [ONE._replace(arrived=True), TWO]
    assert step(files=files) == Step("file", file=2)
    assert step(files=[ONE._replace(arrived=True), TWO._replace(arrived=True)]) == Step("there")
    assert arrived([ONE._replace(arrived=True), TWO, VIDEO], there("v.mp4", "else.jpg")) == {1, 3}


@pytest.mark.parametrize(
    ("state", "passed", "files", "enough"),
    [
        ("application", False, 0, 2),
        ("application", False, 1, 1),  # the curator has something: one more view of it is enough
        ("rejected", False, 3, 2),  # a new kit
        ("rejected", True, 3, 1),  # the product is passed: one photo opens the take
        ("rejected", True, 0, 1),
    ],
)
def test_how_many_photos(state, passed, files, enough):
    assert at_least(state=state, passed=passed, there=files) == enough


def test_old_words_are_not_an_answer():
    assert fresh_words("Зніміть ще раз", None) == "Зніміть ще раз"
    assert fresh_words("Зніміть ще раз", "Зніміть ще раз") is None
    assert fresh_words("Добре", "Зніміть ще раз") == "Добре"
    assert fresh_words(None, "Зніміть ще раз") is None


@pytest.mark.parametrize(
    ("prints", "kits", "said"),
    [
        ([(61, 1)], 1, 2),
        ([(60, 1)], 1, 1),
        ([(3600, 1), (1800, 2), (30, 1)], 1, 121),
        ([(7200, 1)], 4, 30),
        ([(7201, 1)], 4, 31),
        ([(3600, 1), (None, 1)], 1, None),
        ([], 1, None),
        ([(3600, 1)], 0, None),
        ([(0, 1)], 1, None),
    ],
)
def test_the_minutes_of_a_kit(prints, kits, said):
    assert minutes(prints, kits) == said
