"""Where the SKUs and the DrukArmy codes of a merged product go. No combination of the first that has a
SKU gets another one, and nothing becomes ambiguous."""

from __future__ import annotations

import itertools
import random

import pytest

from backend.app.schemas.product_merge import MergeAnswers, MergeTo as To
from backend.app.services import product_skus
from backend.app.services.product_merge_plan import CodeMove, CodeView, SkuMove, plan
from backend.app.services.product_skus import SkuRow
from backend.tests.unit.test_product_merge_plan import FRAG, TYPE, W600, W1000, WEIGHT, eighteen, group, nineteen, side


def row(id: int, sku: str, options: dict[int, int] | None = None) -> SkuRow:
    """``options`` – option → group."""
    return SkuRow(id, sku, frozenset(options or ()), options or {})


def goes(first, second, **answers) -> tuple[SkuMove, ...]:
    done = plan(first, second, MergeAnswers(**answers))
    assert done.problems == () and done.refusals == ()
    return done.skus


def test_the_owners_case():
    done = plan(eighteen(), nineteen(), MergeAnswers())
    assert done.skus == ()
    # The group is a person's there, and the code finds it by its trait.
    assert done.codes == (CodeMove(1, None, frozenset({FRAG})),)


def test_a_sku_stands_on_all_that_the_second_is():
    """Its own SKU names no option, and neither do the ones it had no need to name."""
    second = nineteen()
    second = side(2, second.groups, second.parts, skus=(row(5, "A-1000"),), codes=second.codes)
    assert goes(eighteen(), second) == (SkuMove(5, "A-1000", frozenset({FRAG, W1000}), None),)


def test_without_groups_it_becomes_the_firsts_own():
    second = side(2, skus=(row(5, "B"),))
    assert goes(side(1), second) == (SkuMove(5, "B", frozenset(), None),)
    assert goes(side(1, skus=(row(1, "A"),)), second) == (SkuMove(5, "B", None, "place_taken"),)


def test_a_place_that_is_taken():
    first = side(1, [group(1, "Вага", (11, "600"))], skus=(row(1, "A-600", {11: 1}),))
    second = side(
        2, [group(2, "Вага", (21, "600"), (22, "800"))], skus=(row(5, "B-600", {21: 2}), row(6, "B-800", {22: 2}))
    )
    assert goes(first, second) == (
        SkuMove(5, "B-600", None, "place_taken"),
        SkuMove(6, "B-800", frozenset({22}), None),
    )


def test_a_sku_the_first_reads_as_its_own_is_not_changed():
    first = side(1, [group(1, "Вага", (11, "600"))], skus=(row(1, "A"),))
    second = side(2, [group(2, "Вага", (21, "600"), (22, "800"))], skus=(row(5, "B-600", {21: 2}),))
    assert goes(first, second) == (SkuMove(5, "B-600", None, "changes_first"),)
    # A combination that had none may get one.
    bare = side(1, first.groups)
    assert goes(bare, second) == (SkuMove(5, "B-600", frozenset({11}), None),)


COLOUR, TAIL = group(1, "Колір", (11, "чорний"), (12, "білий")), group(2, "Хвіст", (21, "прямий"), (22, "кутовий"))
THEIR_COLOUR, THEIR_TAIL = (
    group(3, "Колір", (31, "чорний"), (32, "сірий")),
    group(4, "Хвіст", (41, "прямий"), (42, "ні")),
)


def test_an_ambiguous_one_goes():
    first = side(1, [COLOUR, TAIL], skus=(row(1, "A-black", {11: 1}),))
    second = side(2, [THEIR_COLOUR, THEIR_TAIL], skus=(row(5, "B-straight", {41: 4}),))
    assert goes(first, second) == (SkuMove(5, "B-straight", None, "ambiguous"),)


def test_the_larger_set_is_placed_first():
    """The two smaller ones are told apart by the row of both, whatever their numbers."""
    second = side(
        2,
        [THEIR_COLOUR, THEIR_TAIL],
        skus=(row(5, "grey", {32: 3}), row(6, "none", {42: 4}), row(7, "both", {32: 3, 42: 4}), row(8, "own")),
    )
    assert goes(side(1, [COLOUR, TAIL]), second) == (
        SkuMove(7, "both", frozenset({32, 42}), None),
        SkuMove(5, "grey", frozenset({32}), None),
        SkuMove(6, "none", frozenset({42}), None),
        SkuMove(8, "own", frozenset(), None),
    )


def test_a_sku_that_could_change_only_what_nobody_can_order_stays():
    """Every black one has a SKU of its own already, so «black» alone reaches none of them."""
    first = side(
        1,
        [COLOUR, TAIL],
        skus=(row(1, "A"), row(2, "A-bs", {11: 1, 21: 2}), row(3, "A-ba", {11: 1, 22: 2})),
    )
    second = side(2, [THEIR_COLOUR, THEIR_TAIL], skus=(row(5, "B-black", {31: 3}),))
    assert goes(first, second) == (SkuMove(5, "B-black", frozenset({11}), None),)


def test_the_codes_of_both():
    first = side(1, [COLOUR], codes=(CodeView(1, "W1", 1, frozenset({11})),))
    second = side(2, [group(3, "Колір", (31, "сірий")), TAIL], codes=(CodeView(2, "W2", 3, frozenset({31})),))
    done = plan(first, second, MergeAnswers(first_as={2: To(name="без хвоста")}))
    (made,) = [option.id for option in done.options if option.id < 0]
    assert done.codes == (
        CodeMove(1, 1, frozenset({11, made})),
        CodeMove(2, 1, frozenset({31})),  # a group of a code stays one
    )
    assert done.numbered({made: 90}).codes[0].options == {11, 90}
    moved = side(2, second.groups, codes=(CodeView(2, "W2", 2, frozenset()),))
    assert plan(first, moved, MergeAnswers(first_as={2: To(to=21)})).codes[1] == CodeMove(2, 2, frozenset())


def test_numbers_of_new_options_reach_the_skus():
    second = side(2, skus=(row(5, "B"),))
    done = plan(side(1, [COLOUR]), second, MergeAnswers(standing={1: To(name="сірий")}))
    (made,) = [option.id for option in done.options]
    assert done.skus == (SkuMove(5, "B", frozenset({made}), None),)
    assert done.numbered({made: 90}).skus == (SkuMove(5, "B", frozenset({90}), None),)


@pytest.mark.parametrize("seed", range(4))
def test_no_sku_of_the_first_changes(seed):
    rng = random.Random(seed)
    placed = gone = 0
    for _ in range(5000):
        numbers = itertools.count(1)
        first, second = _random(rng, 1, numbers), _random(rng, 2, numbers)
        given = MergeAnswers(
            standing={g.id: To(to=rng.choice([None, *(o for o, _ in g.options)]), name="x") for g in first.groups},
            first_as={g.id: To(to=rng.choice([None, *(o for o, _ in g.options)]), name="x") for g in second.groups},
        )
        done = plan(first, second, given)
        assert done.problems == ()
        where = {o: g.id for g in first.groups for o, _ in g.options} | {o.id: o.group_id for o in done.options}
        rows = list(first.skus)
        for move in done.skus:
            if move.options is None:
                gone += 1
            else:
                placed += 1
                rows.append(SkuRow(move.id, move.sku, move.options, {o: where[o] for o in move.options}))
        assert len({r.options for r in rows}) == len(rows)
        assert product_skus.conflicts(rows) == []
        for chosen in itertools.product(*([o for o, _ in g.options] for g in first.groups)):
            had = product_skus.resolve(first.skus, chosen)
            if had is not None:
                assert product_skus.resolve(rows, {*chosen, *done.map.target_standing.values()}) == had
    assert placed > 1000 and gone > 300


def _random(rng: random.Random, id: int, numbers):
    groups = [
        group(next(numbers), name, *[(next(numbers), word) for word in rng.sample(["a", "b", "c"], rng.randint(1, 3))])
        for name in rng.sample(["Вага", "Колір", "Тип"], rng.randint(0, 3))
    ]
    rows: list[SkuRow] = []
    for _ in range(rng.randint(0, 4)):
        named = {rng.choice(g.options)[0]: g.id for g in groups if rng.random() < 0.5}
        new = [*rows, row(next(numbers), f"{id}-{len(rows)}", named)]
        if len({r.options for r in new}) == len(new) and not product_skus.conflicts(new):
            rows = new
    return side(id, groups, skus=tuple(rows))


@pytest.mark.parametrize("seed", range(40))
def test_a_row_more_is_ambiguous_with_itself_alone(seed):
    """What ``conflicts_with`` says of one row is what comparing every pair twice would."""
    rnd = random.Random(seed)
    groups = {g: range(g * 10, g * 10 + 3) for g in (1, 2, 3)}
    rows: dict[frozenset[int], SkuRow] = {}
    for id in range(1, 9):
        named = {rnd.choice(options): g for g, options in groups.items() if rnd.random() < 0.6}
        rows.setdefault(frozenset(named), row(id, f"S{id}", named))
    *placed, new = rows.values()
    more = set(product_skus.conflicts([*placed, new])) - set(product_skus.conflicts(placed))
    assert product_skus.conflicts_with(new, placed) is bool(more)
    assert all(new.id in pair for pair in more)
