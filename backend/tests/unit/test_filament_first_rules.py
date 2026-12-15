"""The pure rules of «Loaded filament first» (upstream #3587, G02 N12): the stored limit, the wait's priority and
the sentences a row and a notification read, in both languages."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.app.services import filament_first as rules
from backend.app.services.filament_deficit import SlotShortfall

NOW = datetime(2030, 5, 1, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("stored", "hours"),
    [(None, 48), ("None", None), ("", None), ("12", 12), ("0", 1), ("99999", 8760), ("soon", 48)],
)
def test_the_stored_limit(stored, hours):
    assert rules.parse_max_wait(stored) == hours


def _job(created_hours_ago: float, scheduled_hours_ago: float | None = None):
    created = (NOW - timedelta(hours=created_hours_ago)).replace(tzinfo=None)
    scheduled = (
        None if scheduled_hours_ago is None else (NOW - timedelta(hours=scheduled_hours_ago)).replace(tzinfo=None)
    )
    return SimpleNamespace(created_at=created, scheduled_time=scheduled)


def test_no_limit_is_no_suffix_and_never_priority():
    assert rules.wait_suffix(_job(1000), NOW, None, "en") == ("", False)


def test_the_hours_left_round_up_and_the_deadline_gives_priority():
    assert rules.wait_suffix(_job(1.5), NOW, 48, "en") == (" · priority in 47 h", False)
    assert rules.wait_suffix(_job(47.9), NOW, 48, "en") == (" · priority in 1 h", False)
    assert rules.wait_suffix(_job(48), NOW, 48, "en") == (" · has priority", True)


def test_the_wait_runs_from_the_later_of_queued_and_scheduled():
    """A job queued long ago but scheduled an hour ago has waited an hour."""
    assert rules.wait_suffix(_job(100, scheduled_hours_ago=1), NOW, 48, "en") == (" · priority in 47 h", False)


def test_ukrainian_sentences():
    suffix, _ = rules.wait_suffix(_job(1.5), NOW, 48, "uk")
    assert rules.wait_text("PLA", suffix, "uk") == "Чекає на філамент: PLA · пріоритет через 47 год"
    assert rules.shows_priority("Чекає на філамент: PLA · має пріоритет", "uk")
    assert not rules.shows_priority("Чекає на філамент: PLA · пріоритет через 2 год", "uk")


def test_the_short_spools_and_their_notice():
    shortfalls = [
        SlotShortfall(slot_label="A2", global_tray_id=1, needed_grams=40.04, available_grams=12.4),
        SlotShortfall(slot_label="Ext-L", global_tray_id=254, needed_grams=8.0, available_grams=2.0),
    ]
    loaded = [{"global_tray_id": 1, "type": "PLA"}]

    slots = rules.describe_shortfalls(shortfalls, loaded, "en")

    assert slots == "PLA in A2 (12 g left, needs 40 g), Filament in Ext-L (2 g left, needs 8 g)"
    assert rules.short_notice("X1C-01", slots, "en") == f"Not enough filament on X1C-01: {slots}"
    assert rules.describe_shortfalls(shortfalls[:1], loaded, "uk") == "PLA в A2 (лишилось 12 г, треба 40 г)"


def test_the_waits_a_spool_answers():
    """What a loaded or swapped spool fixes -- never a filament the author may not use or a review."""
    assert {"material_mismatch", "color_mismatch", "pinned_source_empty"} <= rules.WAIT_REASONS
    assert not {"filament_not_allowed", "source_not_allowed", "mapping_review_required"} & rules.WAIT_REASONS
