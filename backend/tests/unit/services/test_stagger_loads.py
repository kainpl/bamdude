"""What a printer weighs in its staggered-start groups: its own number, its model's, or the default."""

import json

import pytest

from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.services.stagger_groups import (
    GLOBAL,
    WHOLE_GROUP,
    LoadFacts,
    StaggerGroupResolver,
    StaggerSplit,
    parse_default_load,
    parse_model_loads,
)

OWN, BY_MODEL, NO_NUMBER, NO_MODEL = 1, 2, 3, 4


def _resolver(raw: str | None, facts: dict[int, LoadFacts], *, default: str | None = None) -> StaggerGroupResolver:
    split = StaggerSplit(default_load=parse_default_load(default), model_loads=parse_model_loads(raw))
    return StaggerGroupResolver(
        split,
        tags_by_printer={},
        tag_names={},
        location_by_printer={},
        parent_by_location={},
        location_names={},
        load_facts=facts,
    )


def test_the_printers_own_load_wins_then_the_models_then_the_default():
    resolver = _resolver(
        '{"X1C": 2}',
        {
            OWN: LoadFacts("X1C", 7),
            BY_MODEL: LoadFacts("X1C", None),
            NO_NUMBER: LoadFacts("P1S", None),
            NO_MODEL: LoadFacts(None, None),
        },
        default="3",
    )
    assert [resolver.load_for(p) for p in (OWN, BY_MODEL, NO_NUMBER, NO_MODEL)] == [7, 2, 3, 3]


@pytest.mark.parametrize("spelling", ["C12", "P1S", "Bambu Lab P1S"])
def test_a_model_is_found_by_any_spelling(spelling):
    assert _resolver('{"P1S": 5}', {1: LoadFacts(spelling, None)}).load_for(1) == 5
    assert _resolver(json.dumps({spelling: 5}), {1: LoadFacts("P1S", None)}).load_for(1) == 5


@pytest.mark.parametrize("bad", ['"four"', "0", "-1", "100001", "true", "2.5", "null"])
def test_an_unreadable_load_is_the_whole_group_never_one(bad):
    resolver = _resolver(f'{{"H2D": {bad}, "X1C": 2}}', {1: LoadFacts("H2D", None), 2: LoadFacts("X1C", None)})
    assert resolver.load_for(1) == WHOLE_GROUP
    assert resolver.load_for(2) == 2


@pytest.mark.parametrize("raw", ["not json", "[1]", "3"])
def test_an_unreadable_table_is_the_whole_group_for_whoever_leans_on_it(raw):
    resolver = _resolver(raw, {1: LoadFacts("H2D", None), 2: LoadFacts("H2D", 4), 3: LoadFacts(None, None)})
    assert [resolver.load_for(p) for p in (1, 2, 3)] == [WHOLE_GROUP, 4, WHOLE_GROUP]


@pytest.mark.parametrize("bad", ["zero", "0", "100001"])
def test_an_unreadable_default_or_own_number_is_the_whole_group_too(bad):
    assert _resolver("{}", {1: LoadFacts("H2D", None)}, default=bad).load_for(1) == WHOLE_GROUP
    assert _resolver("{}", {1: LoadFacts("H2D", 0), 2: LoadFacts("H2D", 100_001)}).load_for(1) == WHOLE_GROUP


@pytest.mark.parametrize("raw", [None, "", "None", "{}"])
def test_nothing_set_is_one_for_everybody(raw):
    resolver = _resolver(raw, {1: LoadFacts("H2D", None)}, default=raw if raw != "{}" else None)
    assert resolver.load_for(1) == 1
    assert resolver.load_for(999) == 1  # a printer the tables do not hold
    assert resolver.loads_uneven is False


def test_two_spellings_of_one_model_read_as_the_heavier():
    assert _resolver('{"C12": 1, "P1S": 3}', {1: LoadFacts("P1S", None)}).load_for(1) == 3


def test_uneven_is_about_the_farms_printers_archived_ones_left_out():
    assert _resolver('{"H2D": 4}', {1: LoadFacts("X1C", None)}).loads_uneven is False
    assert _resolver('{"H2D": 4}', {1: LoadFacts("H2D", None)}).loads_uneven is True
    assert _resolver('{"H2D": 4}', {1: LoadFacts("H2D", None, archived=True)}).loads_uneven is False


def test_a_disabled_stagger_asks_nothing_and_weighs_everybody_one():
    assert StaggerGroupResolver.global_only().load_for(1) == 1


async def test_an_inactive_split_still_reads_the_loads(db_session, printer_factory):
    h2d = await printer_factory(model="H2D")
    own = await printer_factory(model="H2D", stagger_load=9)
    db_session.add(Settings(key="stagger_model_loads", value='{"H2D": 4}'))
    db_session.add(Settings(key="stagger_default_load", value="2"))
    x1c = await printer_factory(model="X1C")
    await db_session.commit()

    resolver = await StaggerGroupResolver.load(db_session, await StaggerSplit.from_settings(db_session))

    assert resolver.groups_for(h2d.id) == {GLOBAL}
    assert [resolver.load_for(p.id) for p in (h2d, own, x1c)] == [4, 9, 2]
    assert resolver.loads_uneven is True


async def test_an_active_split_reads_them_as_well(db_session, printer_factory):
    from backend.app.models.printer_tag import PrinterTag

    tag = PrinterTag(name="Phase 1", name_key="phase 1")
    db_session.add(tag)
    await db_session.flush()
    h2d: Printer = await printer_factory(model="H2D")
    split = StaggerSplit(by_tags=True, tag_ids=frozenset({tag.id}), model_loads=parse_model_loads('{"H2D": 4}'))

    resolver = await StaggerGroupResolver.load(db_session, split)

    assert resolver.groups_for(h2d.id) == {(tag.id, None)}
    assert resolver.load_for(h2d.id) == 4
