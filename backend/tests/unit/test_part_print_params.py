"""Whose a part's print parameters are, and what a person's save makes of them (spec drukarmy-files, §1)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.schemas.product import PartPrintParams, PartPrintParamsIn
from backend.app.services.part_print_params import by_person, last_said, own, same_as, typed, when_told
from backend.app.services.print_groups import asks

THEIRS = {
    "layer_height": 0.2,
    "infill_percent": 15,
    "materials": ["PETG"],
    "nozzles": ["0.4"],
    "notes": "без підтримок",
    "print_minutes": 130,
    "weight_g": 35,
    "unread": {"wall_loops": "2-3", "supports_g": "трохи"},
    "source": {"from": "drukarmy", "updated_at": "2026-05-01", "raw": {"id": 5, "product_infill_type_id": 7}},
}


def given(**changes) -> PartPrintParamsIn:
    """What the window sends for THEIRS, changed."""
    said = {name: THEIRS[name] for name in ("layer_height", "infill_percent", "materials", "nozzles", "notes")}
    return PartPrintParamsIn(**{**said, "keep_unread": ["wall_loops", "infill_type"], **changes})


def test_weight_and_time_are_nobodys_change():
    assert own(THEIRS) == own({**THEIRS, "weight_g": 40, "print_minutes": 5, "source": {**THEIRS["source"], "id": 6}})
    assert own(THEIRS) != own({**THEIRS, "layer_height": 0.3})
    assert own(None) == own({}) == own({"weight_g": 3, "source": {"from": "drukarmy"}}) == {}


def test_a_save_that_changes_nothing_stays_theirs():
    assert by_person(THEIRS, given()) == THEIRS
    assert not typed(THEIRS)


def test_a_change_is_the_persons():
    saved = by_person(THEIRS, given(layer_height=0.3))
    assert typed(saved) and saved["source"]["from"] == "person"
    assert (saved["layer_height"], saved["weight_g"], saved["print_minutes"]) == (0.3, 35, 130)
    assert "updated_at" not in saved["source"] and "id" not in saved["source"].get("raw", {})
    assert PartPrintParams.read(saved).source.infill_number == 7  # what is not dismissed stays said


def test_parameters_of_a_part_that_had_none():
    saved = by_person(
        None, PartPrintParamsIn(layer_height=0.16, supports=False, nozzles=[0.4, 0.60], materials=["PLA"])
    )
    assert saved == {
        "layer_height": 0.16,
        "supports": False,
        "materials": ["PLA"],
        "nozzles": ["0.4", "0.6"],
        "source": {"from": "person"},
    }


def test_a_persons_section_remembers_what_drukarmy_said_last():
    assert last_said(THEIRS) == own(THEIRS) and last_said(None) is None
    saved = by_person(by_person(THEIRS, given(layer_height=0.3)), given(layer_height=0.4))
    assert last_said(saved) == own(THEIRS) == last_said(same_as(THEIRS, {"layer_height": 0.1}))
    told = when_told(saved, {"layer_height": 0.16})
    assert (last_said(told), own(told), typed(told)) == ({"layer_height": 0.16}, own(saved), True)
    assert last_said(by_person(None, PartPrintParamsIn(layer_height=0.2))) is None  # nobody said anything


def test_whose_they_are():
    """A person's from their save on, also when DrukArmy says the same, until they empty the section."""
    changed = by_person(THEIRS, given(layer_height=0.3))
    assert typed(changed) and typed(by_person(changed, given())) and typed(when_told(changed, own(changed)))
    assert not any(typed(params) for params in (THEIRS, None, {}, by_person(changed, PartPrintParamsIn())))
    bare = {"wall_loops": 6}  # of a part whose parameters nobody signed
    assert typed(bare) and last_said(bare) is None and typed(when_told(bare, {"wall_loops": 3}))


def test_an_emptied_section_is_not_typed():
    saved = by_person(THEIRS, PartPrintParamsIn())
    assert own(saved) == {} and not typed(saved)
    assert (saved["weight_g"], saved["print_minutes"], saved["unread"]) == (35, 130, {"supports_g": "трохи"})
    assert by_person({"layer_height": 0.2}, PartPrintParamsIn()) is None


def test_an_unread_word_goes_with_its_cross_or_a_value():
    crossed = by_person(THEIRS, given(keep_unread=["infill_type"]))
    assert "wall_loops" not in crossed["unread"] and own(crossed) != own(THEIRS)
    written = by_person(THEIRS, given(wall_loops=3))
    assert (written["wall_loops"], "wall_loops" in written["unread"]) == (3, False)
    # The type of infill that came as a number alone is said beside its field like any other word.
    assert PartPrintParams.read(by_person(THEIRS, given(keep_unread=["wall_loops"]))).source.infill_number is None
    named = by_person(THEIRS, given(infill_type="gyroid"))
    assert named["infill_type"] == "gyroid" and PartPrintParams.read(named).source.infill_number is None


def test_nobody_invents_an_unread_word():
    saved = by_person(
        {"layer_height": 0.2}, PartPrintParamsIn(layer_height=0.3, keep_unread=["top_layers", "infill_type"])
    )
    assert saved == {"layer_height": 0.3, "source": {"from": "person"}}


def test_same_as_takes_what_divides_and_nothing_else():
    target = {"wall_loops": 5, "notes": "своя", "weight_g": 9, "unread": {"layer_height": "тонко", "notes_x": "?"}}
    same = same_as(target, THEIRS)
    assert asks(same, with_materials=True) == asks(THEIRS, with_materials=True)
    assert (same["notes"], same["weight_g"], "wall_loops" in same) == ("своя", 9, False)
    assert typed(same)
    assert same_as(same, THEIRS) == same  # already so: nothing is written


def test_same_as_a_part_with_nothing_said():
    same = same_as({"wall_loops": 5, "weight_g": 9}, None)
    assert same == {"weight_g": 9, "source": {"from": "person"}} and not typed(same)
    assert same_as(None, None) is None


@pytest.mark.parametrize(
    "wrong",
    [
        {"layer_height": 0},
        {"layer_height": 2.5},
        {"wall_loops": -1},
        {"wall_loops": 1.5},
        {"infill_percent": 150},
        {"nozzles": [0.05]},
        {"infill_type": "x" * 65},
        {"materials": ["PLA"] * 11},
        {"supports": "так"},
    ],
)
def test_sense_has_its_limits(wrong):
    with pytest.raises(ValidationError):
        PartPrintParamsIn(**wrong)


def test_blank_words_are_not_said():
    body = PartPrintParamsIn(infill_type="  ", color=" чорний ", notes="", materials=[" ", "PETG "], nozzles=[])
    assert (body.infill_type, body.color, body.notes, body.materials, body.nozzles) == (
        None,
        "чорний",
        None,
        ["PETG"],
        None,
    )
