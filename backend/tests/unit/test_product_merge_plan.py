"""How two products become one: the map, the kits, and every difference by name.

What the first product sells is not changed. That is checked by hand on the cases of the spec, and by
brute force – every combination of both products – on some thousands of random pairs.
"""

from __future__ import annotations

import itertools
import random
import time
from dataclasses import replace

import pytest

from backend.app.schemas.product_merge import MergeAnswers, MergeTo
from backend.app.services.line_composition import availability, composition
from backend.app.services.product_merge_plan import (
    CodeView,
    Difference,
    GroupView,
    MergePlan,
    PartView,
    Problem,
    Side,
    plan,
    suggest,
)
from backend.app.services.product_skus import SkuRow

NEW = MergeTo


def group(id: int, name: str, *options: tuple[int, str], default: int | None = None, **more) -> GroupView:
    return GroupView(id=id, name=name, options=options, default=default or options[0][0], **more)


def part(id: int, name: str, qty: int = 1, bound=None, own=None, **more) -> PartView:
    """``bound`` – group → options."""
    more = {"kind": "printed", "sliced": True, "aliases": (name.lower(),), "sort_order": id, **more}
    key = name.lower() if more["kind"] == "printed" else f"purchased:{name.lower()}"
    if more["kind"] != "printed":
        more["aliases"] = ()
    return PartView(
        id=id,
        name=name,
        name_key=key,
        qty_per_unit=qty,
        bound={g: frozenset(options) for g, options in (bound or {}).items()},
        own_counts=own or {},
        **more,
    )


def side(id: int, groups=(), parts=(), **more) -> Side:
    return Side(
        id=id, name=f"P{id}", catalogue=more.pop("catalogue", True), groups=tuple(groups), parts=tuple(parts), **more
    )


# --- the owner's own two products ------------------------------------------------------

TYPE, WEIGHT, VARIANT = 11, 12, 13
FRAG, BLAST, W600, W1000 = 19, 20, 21, 23


def eighteen(**more) -> Side:
    return side(
        18,
        [
            group(TYPE, "Тип", (FRAG, "Уламково-фугасний"), (BLAST, "Фугасний")),
            group(WEIGHT, "Вага", (W600, "600"), **more),
        ],
        [
            part(333, "3261585_W57872_DA_bottom.stl", bound={TYPE: [FRAG]}),
            part(334, "3388267_W57872_DA_lid.stl"),
            part(335, "3261565_W57872_DA_ur_600.stl", bound={TYPE: [FRAG], WEIGHT: [W600]}),
            part(340, "Гвинт М3", 4, kind="purchased"),
        ],
        skus=(SkuRow(1, "W57872", frozenset({FRAG}), {FRAG: TYPE}),),
    )


def nineteen() -> Side:
    here = {VARIANT: [W1000]}
    return side(
        19,
        [group(VARIANT, "Variant", (W1000, "1000"), theirs=("вага",))],
        [
            part(336, "W57872_DA_ur_1000.stl", bound=here),
            part(337, "W57872_DA_lid.stl", bound=here),
            part(338, "W57872_DA_bottom.stl", bound=here),
        ],
        codes=(CodeView(1, "W57872", VARIANT, frozenset()),),
    )


def after(done: MergePlan, first: Side, second: Side) -> dict[int, PartView]:
    """Every part of the product as it is after the merge."""
    pairs = {theirs: ours for theirs, ours in done.map.parts.items() if theirs != ours}
    changed = {made.part_id: made for made in done.parts}
    found = {}
    for one in [*first.parts, *(p for p in second.parts if p.id not in pairs)]:
        made = changed.get(one.id)
        if made is not None:
            one = replace(one, qty_per_unit=made.qty_per_unit, bound=made.bound, own_counts=made.own_counts)
        joined = [p.sliced for p in second.parts if pairs.get(p.id) == one.id]
        found[one.id] = replace(one, sliced=one.sliced or any(joined))
    return found


def kit(parts, chosen) -> dict[int, int]:
    return {p.id: per for p, per in composition(list(parts), "product", set(chosen), {})}


def test_the_owners_case():
    first, second = eighteen(), nineteen()
    answers, because = suggest(first, second, MergeAnswers())
    assert answers.groups == {VARIANT: NEW(to=WEIGHT)} and because[f"group:{VARIANT}"] == "trait"
    assert answers.options == {W1000: NEW(name="1000")}
    assert answers.standing == {TYPE: NEW(to=FRAG)} and because[f"standing:{TYPE}"] == "sku"
    assert answers.parts == {336: None, 337: 334, 338: 333}
    assert because["part:337"] == because["part:338"] == "file_name" and "part:336" not in because
    assert answers.first_only == {340: True} and because["first_only:340"] == "purchased"
    assert answers.first_as == {}

    done = plan(first, second, MergeAnswers())
    assert (done.answers, done.because, done.problems, done.refusals) == (answers, because, (), ())
    assert (done.map.groups, done.map.options) == ({VARIANT: WEIGHT}, {W1000: W1000})
    assert (done.map.source_standing, done.map.target_standing) == ({TYPE: FRAG}, {})
    assert done.groups == () and [(o.id, o.group_id, o.name) for o in done.options] == [(W1000, WEIGHT, "1000")]
    assert done.unmarked == ()
    parts = after(done, first, second)
    assert parts[336].bound == {TYPE: {FRAG}, WEIGHT: {W1000}}
    assert parts[334].bound == {} and parts[333].bound == {TYPE: {FRAG}}
    assert kit(parts.values(), {FRAG, W1000}) == {333: 1, 334: 1, 336: 1, 340: 4}
    assert done.differences == (
        Difference("count", part_id=340, where=((TYPE, (FRAG,)), (WEIGHT, (W1000,))), was=0, will=4),
    )


# --- the kits ----------------------------------------------------------------------------


def weights(*options: tuple[int, str], id: int = 1, **more) -> GroupView:
    return group(id, "Вага", *options, **more)


def two(first_parts, second_parts, shared: bool = False, **answers) -> tuple[Side, Side, MergePlan]:
    """A first with «600», a second with «1000» (or with «600» too)."""
    options = [(21, "1000"), (22, "600")] if shared else [(21, "1000")]
    first = side(1, [weights((11, "600"))], first_parts)
    second = side(2, [weights(*options, id=2)], second_parts)
    return first, second, plan(first, second, MergeAnswers(groups={2: NEW(to=1)}, **answers))


def test_an_unbound_lid_stays_in_every_kit():
    first, second, done = two([part(1, "lid")], [part(2, "lid", bound={2: [21]})])
    lid = after(done, first, second)[1]
    assert lid.bound == {} and done.differences == ()


def test_the_first_is_right_about_a_shared_option():
    first, second, done = two([part(1, "lid")], [part(2, "lid", 2, bound={2: [22]})], shared=True)
    parts = after(done, first, second)
    assert kit(parts.values(), {11}) == {1: 1} and kit(parts.values(), {21}) == {}
    assert done.differences == (Difference("count", part_id=1, where=((1, (11,)),), was=2, will=1),)


def test_another_count_goes_beside_the_new_option():
    first, second, done = two([part(1, "lid")], [part(2, "lid", 2, bound={2: [21]})])
    lid = after(done, first, second)[1]
    assert (lid.qty_per_unit, lid.bound, lid.own_counts) == (1, {1: {11, 21}}, {21: 2})
    assert done.differences == ()


def test_a_count_that_one_group_cannot_say_is_the_firsts():
    """The first counts by the colour, and the second by the weight: nothing puts both into one group."""
    colour = group(3, "Колір", (31, "чорний"), (32, "білий"))
    first = side(1, [weights((11, "600")), colour], [part(1, "lid", 1, bound={3: [31, 32]}, own={32: 3})])
    second = side(
        2,
        [weights((21, "1000"), id=2), replace(colour, id=4, options=((41, "чорний"), (42, "білий")))],
        [part(2, "lid", 2)],
    )
    done = plan(first, second, MergeAnswers())
    parts = after(done, first, second)
    assert [kit(parts.values(), chosen)[1] for chosen in ({11, 31}, {11, 32}, {21, 31}, {21, 32})] == [1, 3, 1, 3]
    assert {(d.kind, d.was, d.will, dict(d.where)[3]) for d in done.differences} == {
        ("count", 2, 1, (31,)),
        ("count", 2, 3, (32,)),
    }


def test_a_zero_in_the_second_keeps_the_part_out():
    first, second, done = two([part(1, "lid")], [part(2, "lid", 0)])
    parts = after(done, first, second)
    assert kit(parts.values(), {21}) == {} and kit(parts.values(), {11}) == {1: 1}
    assert done.differences == ()


def test_a_zero_in_the_first_enters_only_the_new_options():
    first, second, done = two([part(1, "lid", 0)], [part(2, "lid", 2)])
    parts = after(done, first, second)
    assert kit(parts.values(), {21}) == {1: 2} and kit(parts.values(), {11}) == {}
    assert done.differences == ()


def test_a_zero_with_no_new_option_stays_and_is_named():
    first = side(1, [weights((11, "600"))], [part(1, "lid", 0)])
    second = side(2, [weights((21, "600"), id=2)], [part(2, "lid", 2)])
    done = plan(first, second, MergeAnswers())
    assert after(done, first, second)[1].qty_per_unit == 0
    assert done.differences == (Difference("count", part_id=1, where=(), was=2, will=0),)


def test_the_first_becomes_an_option():
    """Point 4: a first with no groups is one of the second's."""
    first = side(1, [], [part(1, "lid"), part(2, "flask_600"), part(3, "logo")])
    second = side(
        2,
        [weights((21, "600"), (22, "1000"), id=2, default=22)],
        [part(4, "lid"), part(5, "flask_600", bound={2: [21]}), part(6, "flask_1000", bound={2: [22]})],
    )
    done = plan(first, second, MergeAnswers(first_as={2: NEW(to=21)}))
    assert (done.map.groups, done.map.target_standing, done.problems) == ({2: 2}, {2: 21}, ())
    assert [(g.id, g.name, g.default) for g in done.groups] == [(2, "Вага", 21)]
    parts = after(done, first, second)
    assert parts[1].bound == {} and parts[2].bound == parts[3].bound == {2: {21}}
    assert kit(parts.values(), {21}) == {1: 1, 2: 1, 3: 1} and kit(parts.values(), {22}) == {1: 1, 6: 1}


def test_the_first_becomes_an_option_still_to_be_made():
    first = side(1, [], [part(1, "lid")])
    second = side(2, [weights((21, "600"), (22, "1000"), id=2)], [part(4, "lid", 2)])
    unknown = plan(first, second, MergeAnswers())
    assert unknown.problems == (Problem("unanswered", "first_as:2"),) and unknown.map is None
    done = plan(first, second, MergeAnswers(first_as={2: NEW(name=" 800 ")}))
    (made,) = [o for o in done.options if o.id < 0]
    assert (made.group_id, made.name) == (2, "800") and done.map.target_standing == {2: made.id}
    numbered = done.numbered({made.id: 77})
    assert numbered.map.target_standing == {2: 77} and numbered.groups[0].default == 77
    assert [(o.id, o.name) for o in numbered.options] == [(77, "800"), (21, "600"), (22, "1000")]
    lid = after(numbered, first, second)[1]
    assert lid.bound == {2: {77, 21, 22}} and lid.own_counts == {21: 2, 22: 2}
    assert done.differences == ()


def test_a_second_without_groups_becomes_a_new_option():
    """Point 3 the other way round: the first has the weights, and the second is another one."""
    first = side(1, [weights((11, "600"))], [part(1, "lid"), part(2, "flask_600")])
    second = side(2, [], [part(3, "lid"), part(4, "flask_1000")])
    assert plan(first, second, MergeAnswers()).problems == (Problem("unanswered", "standing:1"),)
    done = plan(first, second, MergeAnswers(standing={1: NEW(name="1000")}))
    (made,) = done.options
    parts = after(done, first, second)
    assert parts[4].bound == {1: {made.id}} and parts[2].bound == {1: {11}} and parts[1].bound == {}
    assert kit(parts.values(), {made.id}) == {1: 1, 4: 1} and done.differences == ()


def test_the_same_parts_say_which_option_it_is():
    first = side(
        1,
        [weights((11, "600"), (12, "1000"))],
        [part(1, "lid"), part(2, "a", bound={1: [11]}), part(3, "b", bound={1: [12]})],
    )
    second = side(2, [], [part(4, "lid"), part(5, "b")])
    answers, because = suggest(first, second, MergeAnswers())
    assert answers.standing == {1: NEW(to=12)} and because["standing:1"] == "same_parts"
    answers, because = suggest(second, first, MergeAnswers())
    assert answers.first_as == {1: NEW(to=12)} and because["first_as:1"] == "same_parts"


def test_a_printed_part_only_the_first_has_stays_out_unless_told():
    first, second, done = two([part(1, "lid"), part(3, "logo")], [part(2, "lid")])
    assert done.asked["first_only"] == (3,) and done.answers.first_only == {3: False}
    parts = after(done, first, second)
    assert parts[3].bound == {1: {11}} and done.differences == ()
    first, second, done = two([part(1, "lid"), part(3, "logo")], [part(2, "lid")], first_only={3: True})
    assert after(done, first, second)[3].bound == {}
    assert done.differences == (Difference("count", part_id=3, where=((1, (21,)),), was=0, will=1),)


def test_a_part_bound_there_is_not_asked_about():
    _, _, done = two(
        [part(1, "a", bound={1: [11]}), part(3, "out", 0), part(4, "cube", 0, ignored=True)], [part(2, "b")]
    )
    assert done.asked["first_only"] == () and done.answers.first_only == {}


def test_a_new_part_at_an_option_that_was_there_enters_what_the_first_sells():
    first, second, done = two([part(1, "lid")], [part(2, "lid"), part(3, "new", 2)], shared=True)
    assert kit(after(done, first, second).values(), {11}) == {1: 1, 3: 2}
    assert done.differences == (Difference("enters_first", part_id=3, where=((1, (11,)),), was=0, will=2),)


# --- what stays open ------------------------------------------------------------------------


def test_a_mark_that_would_shut_the_first_goes():
    first = eighteen(strict=True)
    first = replace(first, parts=tuple(p for p in first.parts if p.id != 335))
    done = plan(first, nineteen(), MergeAnswers())
    assert done.unmarked == (WEIGHT,)
    assert Difference("unmarked", group_id=WEIGHT) in done.differences


def test_a_mark_that_was_doing_something_stays():
    assert plan(eighteen(strict=True), nineteen(), MergeAnswers()).unmarked == ()


def test_a_mark_stays_when_no_for_a_part_binds_it_to_what_was():
    first, second, done = two([part(1, "lid"), part(3, "logo")], [part(2, "lid"), part(4, "flask")])
    marked = replace(first, groups=(replace(first.groups[0], strict=True),))
    done = plan(marked, second, MergeAnswers(groups={2: NEW(to=1)}))
    assert after(done, marked, second)[3].bound == {1: {11}} and done.unmarked == ()


def test_what_opens_no_more_is_named():
    first, second, done = two([part(1, "lid"), part(3, "logo", sliced=False)], [part(2, "lid")], first_only={3: True})
    assert [d for d in done.differences if d.kind == "closed"] == [
        Difference("closed", part_id=3, where=((1, (21,)),), reason="part_not_sliced")
    ]


def test_a_first_without_variants_starts_to_need_slices():
    """A product with no groups is never asked for a sliced file; one with groups is."""
    first = side(1, [], [part(1, "lid", sliced=False)])
    second = side(2, [weights((21, "600"), (22, "1000"), id=2)], [part(4, "flask")])
    done = plan(first, second, MergeAnswers(first_as={2: NEW(to=21)}, first_only={1: False}))
    assert [d for d in done.differences if d.kind == "closed"] == [
        Difference("closed", part_id=1, where=((2, (21,)),), reason="part_not_sliced")
    ]


def test_another_percentage_is_named():
    _, _, done = two([part(1, "lid", extra_percent=5)], [part(2, "lid", extra_percent=10)])
    assert done.differences == (Difference("extra", part_id=1, was=10, will=5),)


# --- questions, problems, refusals --------------------------------------------------------------


def test_problems():
    first = side(1, [weights((11, "600")), group(3, "Колір", (31, "чорний"))], [part(1, "lid"), part(5, "cap")])
    second = side(
        2,
        [weights((21, "1000"), (22, "800"), id=2), group(4, "Магніт", (41, "так"))],
        [part(2, "a"), part(3, "b")],
    )
    good = MergeAnswers(standing={3: NEW(to=31)}, first_as={4: NEW(name="ні")})

    def ask(**changes):
        return plan(first, second, good.model_copy(update=changes)).problems

    assert ask() == ()
    assert ask(standing={}) == (Problem("unanswered", "standing:3"),)
    assert ask(options={21: NEW(to=11), 22: NEW(to=11)}) == (Problem("two_into_one", "option:22"),)
    assert ask(groups={2: NEW(to=1), 4: NEW(to=1)}) == (Problem("two_into_one", "group:4"),)
    assert ask(parts={2: 1, 3: 1}) == (Problem("two_into_one", "part:3"),)
    assert ask(options={21: NEW(name=" 600 ")}) == (Problem("name_taken", "option:21"),)
    assert ask(options={21: NEW(name="Нова"), 22: NEW(name="нова")}) == (Problem("name_taken", "option:22"),)
    assert ask(options={21: NEW(name="  ")}) == (Problem("name_empty", "option:21"),)
    assert ask(groups={4: NEW(name="колір")}) == (Problem("name_taken", "group:4"),)
    assert ask(first_as={4: NEW(name="Так")}) == (Problem("name_taken", "first_as:4"),)
    assert ask(standing={3: NEW()}) == (Problem("name_empty", "standing:3"),)
    assert ask(standing={3: NEW(name="Чорний")}) == (Problem("name_taken", "standing:3"),)


def test_a_group_with_no_options_is_not_asked_about():
    first = side(1, [GroupView(1, "Порожня", (), None)], [part(1, "lid")])
    second = side(2, [GroupView(2, "Теж", (), None)], [part(2, "lid")])
    done = plan(first, second, MergeAnswers())
    assert done.problems == () and not any(done.asked[point] for point in ("groups", "options", "standing", "first_as"))
    assert (done.map.groups, done.map.options, done.map.source_standing) == ({}, {}, {})


def test_an_answer_for_another_group_is_forgotten():
    """The person chose another group: the option of the first one is nothing in it."""
    first = side(1, [weights((11, "600")), group(3, "Маса", (31, "1000"))], [part(1, "lid")])
    second = side(2, [weights((21, "1000"), id=2)], [part(2, "lid")])
    answers, because = suggest(first, second, MergeAnswers(groups={2: NEW(to=3)}, options={21: NEW(to=11)}))
    assert answers.options == {21: NEW(to=31)} and because["option:21"] == "same_name"


def test_a_group_goes_to_the_one_that_is_called_like_it():
    """«Yes» is in both of the first's groups, and in both of the second's."""
    first = side(1, [group(1, "Магніт", (11, "так")), group(2, "Підставка (мм)", (21, "ні"))])
    second = side(2, [group(3, "підставка", (31, "так")), group(4, "Магніт", (41, "ні"))])
    answers, because = suggest(first, second, MergeAnswers())
    assert answers.groups == {3: NEW(to=2), 4: NEW(to=1)} and because["group:3"] == "same_name"
    other = side(2, [group(3, "Variant", (31, "ТАК"))])
    answers, because = suggest(first, other, MergeAnswers())
    assert answers.groups == {3: NEW(to=1)} and because["group:3"] == "same_option"


def codes(done: MergePlan) -> list[str]:
    return [refusal.code for refusal in done.refusals]


def test_refusals():
    lid = part(1, "lid")
    first, second = side(1, [], [lid]), side(2, [], [part(2, "lid")])
    assert codes(plan(first, first, MergeAnswers())) == ["itself"]
    assert codes(plan(replace(first, catalogue=False), second, MergeAnswers())) == ["first_not_catalogue"]
    assert codes(plan(first, replace(second, catalogue=False), MergeAnswers())) == []
    cube = side(1, [], [part(1, "lid", 0, ignored=True)])
    used = side(2, [], [part(2, "lid", in_use=True)])
    refused = plan(cube, used, MergeAnswers())
    assert codes(refused) == ["not_counted"] and refused.map is None and refused.differences == ()
    assert (refused.refusals[0].first, refused.refusals[0].second) == ((1,), (2,))
    assert codes(plan(cube, second, MergeAnswers())) == []


def test_names_that_lead_to_two_parts():
    both = side(1, [], [part(1, "lid"), part(3, "cap")])
    one = side(2, [], [part(2, "lid", aliases=("lid", "cap"))])
    refused = plan(both, one, MergeAnswers())
    assert codes(refused) == ["names_of_two"]
    assert (refused.refusals[0].first, refused.refusals[0].second) == ((1, 3), (2,))
    refused = plan(one, both, MergeAnswers())
    assert (refused.refusals[0].first, refused.refusals[0].second) == ((2,), (1, 3))


def test_forced_pairs():
    """One name is one part of a product, whatever is answered."""
    first = side(1, [], [part(1, "кришка", aliases=("кришка", "lid")), part(3, "Гвинт М3", 4, kind="purchased")])
    second = side(2, [], [part(2, "lid"), part(4, "гвинт м3", 2, kind="purchased"), part(5, "x")])
    done = plan(first, second, MergeAnswers(parts={2: None, 4: None, 5: None}))
    assert done.forced == {2: 1, 4: 3} and done.map.parts == {2: 1, 4: 3, 5: 5}
    taken = plan(first, second, MergeAnswers(parts={5: 1}))
    assert taken.problems == (Problem("two_into_one", "part:5"),)
    # A purchased one cannot become a printed one.
    assert plan(first, second, MergeAnswers(parts={5: 3})).answers.parts[5] is None


def test_a_suggestion_gives_way_to_an_answer():
    first = side(1, [], [part(1, "57872_lid.stl")])
    second = side(2, [], [part(2, "lid.stl"), part(3, "other")])
    assert suggest(first, second, MergeAnswers())[0].parts == {2: 1, 3: None}
    assert suggest(first, second, MergeAnswers(parts={3: 1}))[0].parts == {2: None, 3: 1}
    # Two that look like one: nobody is guessed.
    second = side(2, [], [part(2, "lid.stl"), part(3, "61000_lid.stl")])
    assert suggest(first, second, MergeAnswers())[0].parts == {2: None, 3: None}


# --- any two products ----------------------------------------------------------------------------

NAMES = ["lid", "cap", "57872_lid", "flask", "base", "hook", "logo"]
WORDS = ["600", "800", "1000", "так", "ні"]


def random_side(rng: random.Random, id: int, numbers) -> Side:
    groups = [
        group(
            next(numbers),
            name,
            *[(next(numbers), word) for word in rng.sample(WORDS, rng.randint(1, 3))],
            strict=rng.random() < 0.3,
        )
        for name in rng.sample(["Вага", "Колір", "Магніт", "Тип"], rng.randint(0, 3))
    ]
    parts = []
    for name in rng.sample(NAMES, rng.randint(0, 5)):
        bound = {
            g.id: rng.sample([o for o, _ in g.options], rng.randint(1, len(g.options)))
            for g in groups
            if rng.random() < 0.4
        }
        qty, own = rng.choice([0, 1, 1, 1, 2, 3]), {}
        if bound and rng.random() < 0.4:
            own = {o: rng.randint(1, 4) for o in rng.choice(list(bound.values())) if rng.random() < 0.6}
        kind = "purchased" if rng.random() < 0.2 else "printed"
        ignored = kind == "printed" and qty == 0 and rng.random() < 0.3
        parts.append(
            part(
                next(numbers),
                name,
                qty,
                bound,
                own,
                kind=kind,
                ignored=ignored,
                sliced=rng.random() < 0.8,
                extra_percent=rng.choice([0, 0, 0, 5]),
            )
        )
    return side(id, groups, parts)


def random_answers(rng: random.Random, first: Side, second: Side) -> MergeAnswers:
    """What BamDude does not know, and now and then what it does, is drawn."""
    given = MergeAnswers()
    for g in second.groups:
        if rng.random() < 0.4:
            given.groups[g.id] = NEW(to=rng.choice([None, *(h.id for h in first.groups)]), name=f"нова {g.id}")
    answers, _ = suggest(first, second, given)
    given.groups = answers.groups
    for g in second.groups:
        target = next((h for h in first.groups if h.id == answers.groups[g.id].to), None)
        if target is None:
            to = rng.choice([None, *(o for o, _ in g.options)])
            given.first_as[g.id] = NEW(to=to, name=f"перший {g.id}")
        for option, _ in g.options:
            if target is not None and rng.random() < 0.4:
                to = rng.choice([None, *(o for o, _ in target.options)])
                given.options[option] = NEW(to=to, name=f"новий {option}")
    taken = {answer.to for answer in answers.groups.values()}
    for h in first.groups:
        if h.id not in taken:
            given.standing[h.id] = NEW(to=rng.choice([None, *(o for o, _ in h.options)]), name=f"другий {h.id}")
    for p in second.parts:
        if rng.random() < 0.2:
            given.parts[p.id] = rng.choice([None, *(q.id for q in first.parts if q.kind == p.kind)])
    for q in first.parts:
        if rng.random() < 0.5:
            given.first_only[q.id] = rng.random() < 0.5
    return given


def combinations_of(groups: dict[int, list[int]]) -> list[dict[int, int]]:
    return [dict(zip(groups, chosen, strict=True)) for chosen in itertools.product(*groups.values())]


def covers(difference: Difference, chosen: dict[int, int]) -> bool:
    return all(chosen[g] in options for g, options in difference.where)


def reasons(product: Side, chosen: dict[int, int], strict: set[int], parts=None, groups=True) -> set[tuple]:
    if not groups:
        return set()
    parts = list(product.parts) if parts is None else list(parts)
    found = availability(parts, chosen, {p.id for p in parts if p.sliced}, strict)
    return {(u.code, u.part_id if u.code == "part_not_sliced" else u.option_id) for u in found}


def check(first: Side, second: Side, answers: MergeAnswers) -> bool:
    done = plan(first, second, answers)
    assert done == plan(first, second, answers)
    if done.problems or done.refusals:
        assert done.map is None and done.differences == ()
        return False
    parts = after(done, first, second)
    m = done.map
    pairs = {theirs: ours for theirs, ours in m.parts.items() if theirs != ours}
    strict = {g.id for g in first.groups if g.strict} | {
        g.id for g in second.groups if g.strict and m.groups[g.id] == g.id
    }
    strict -= set(done.unmarked)
    grouped = bool(first.groups or second.groups)
    enters = [d for d in done.differences if d.kind == "enters_first"]
    counts = [d for d in done.differences if d.kind == "count"]
    closed = [d for d in done.differences if d.kind == "closed"]
    used = set()

    def shut(d: Difference) -> tuple:
        return (d.reason, d.part_id if d.reason == "part_not_sliced" else d.option_id)

    # Everything the first sold is what it was.
    sold = combinations_of({g.id: [o for o, _ in g.options] for g in first.groups})
    for chosen in sold:
        now = {**chosen, **m.target_standing}
        was, will = kit(first.parts, chosen.values()), kit(parts.values(), now.values())
        entered = {d.part_id: d.will for d in enters if covers(d, now)}
        assert will == {**was, **entered}
        used |= {d for d in enters if covers(d, now)}
        if not reasons(first, chosen, {g.id for g in first.groups if g.strict}, groups=bool(first.groups)):
            left = reasons(first, now, strict, parts.values(), grouped)
            named = {shut(d) for d in closed if covers(d, now)}
            assert left <= named
            unsliced = {("part_not_sliced", p) for p in entered}
            assert left <= unsliced or not first.groups
            used |= {d for d in closed if covers(d, now) and shut(d) in left}
    new = {o.id for o in done.options} - set(m.target_standing.values())
    had = {p.id: p for p in first.parts}
    otherwise = set()  # pairs that count differently at a new option
    # Every other change of what the second sold is named, with its numbers.
    for chosen in combinations_of({g.id: [o for o, _ in g.options] for g in second.groups}):
        now = {**m.source_standing, **{m.groups[g]: m.options[o] for g, o in chosen.items()}}
        was = {pairs.get(p, p): n for p, n in kit(second.parts, chosen.values()).items()}
        will = kit(parts.values(), now.values())
        changed = {p: (was.get(p, 0), will.get(p, 0)) for p in was | will if was.get(p, 0) != will.get(p, 0)}
        named = {d.part_id: (d.was, d.will) for d in counts if covers(d, now)}
        assert changed == named
        used |= {d for d in counts if covers(d, now)}
        if new & set(now.values()):
            otherwise |= {p for p, (before, after_) in changed.items() if before and after_}
        if not reasons(second, chosen, {g.id for g in second.groups if g.strict}, groups=bool(second.groups)):
            left = reasons(second, now, strict, parts.values(), grouped)
            assert left <= {shut(d) for d in closed if covers(d, now)}
            used |= {d for d in closed if covers(d, now) and shut(d) in left}
    assert used == {*enters, *counts, *closed}  # and nothing is named that is not so
    # A count beside a new option is there only when it says it all.
    for made in done.parts:
        if made.part_id in otherwise and had[made.part_id].qty_per_unit:
            assert made.own_counts == had[made.part_id].own_counts
    return True


@pytest.mark.parametrize("seed", range(6))
def test_any_two_products(seed):
    rng, merged = random.Random(seed), 0
    for _ in range(500):
        numbers = itertools.count(1)
        first, second = random_side(rng, 1, numbers), random_side(rng, 2, numbers)
        merged += check(first, second, random_answers(rng, first, second))
    assert merged > 150


@pytest.mark.parametrize("skus", [0, 100, 300])
def test_a_large_product_is_planned_at_once(skus):
    def large(id: int, base: int, own: bool) -> Side:
        groups = [
            group(
                base + g,
                f"Група {g}",
                *[(base + 100 * (g + 1) + o, f"{o + base * (g == 0)}") for o in range(50)],
                strict=g == 1,
            )
            for g in range(3)
        ]
        parts = [
            part(
                base + 1000 + n,
                f"{'a' if own else 'b'}{n}" if n % 3 else f"shared{n}",
                1 + n % 2,
                {g.id: [g.options[(n * 7 + k) % 50][0] for k in range(5)] for g in groups[: n % 4]},
                sliced=n % 5 != 0,
            )
            for n in range(60)
        ]
        # A SKU on every combination that is sold, as a farm that lives by them has it.
        named = [
            [(g.id, g.options[at][0]) for g, at in zip(groups, (n % 50, n // 50, n % 7), strict=True)]
            for n in range(skus)
        ]
        rows = tuple(
            SkuRow(base + n, f"{id}-{n}", frozenset(o for _, o in of), {o: g for g, o in of})
            for n, of in enumerate(named)
        )
        return side(id, groups, parts, skus=rows)

    first, second = large(1, 10_000, True), large(2, 20_000, False)
    took = []
    while not took or (min(took) >= 1 and len(took) < 3):  # a busy machine gets another try
        began = time.process_time()
        done = plan(first, second, MergeAnswers())
        took.append(time.process_time() - began)
    assert min(took) < 1
    assert done.problems == () and done.map is not None
