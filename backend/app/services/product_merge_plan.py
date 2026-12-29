"""How two products become one: the map, the kits after it, and every difference by name.

Spec workshop-product-merge. Pure – no database and no session: both products come as plain values
(:class:`Side`), and the preview and the merge ask :func:`plan` alike. *The first* is the product that
stays, *the second* the one that goes.

**What the first sells is not changed.** For a group ``G`` of the first after the merge ``old`` are the
options that stand for what the first sells: all it had; in a group that comes from the second, the one
the first is (``MergeMap.target_standing``). Every other option is ``new``. ``theirs`` are the options
the second's combinations take: what its own became; in a group it does not have, the one the second is
(``MergeMap.source_standing``). Bindings are worked out group by group, where «not bound» stands for
``old`` in the first and for ``theirs`` in the second:

========================================  =====================================================  ==========
a part                                    bound after                                            count
========================================  =====================================================  ==========
of both                                   the first's and what of the second's is new            the first's
of both, 0 in the first                   the second's, in one group only what of it is new      the second's
of both, 0 in the second                  the first's; not bound – what was there                the first's
of both, «not counted» in the first       as it was                                              0
new                                       the second's                                           the second's
only in the first, kept out of the new    as it was; not bound – what was there                  its own
========================================  =====================================================  ==========

An option still to be made has a negative number here; :meth:`MergePlan.numbered` puts in the real ones.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import product as every

from backend.app.models.product import sku_key
from backend.app.models.product_variant import bare_name, variant_key
from backend.app.schemas.product_merge import MergeAnswers, MergeTo
from backend.app.services.line_composition import availability, in_kit, standard_per
from backend.app.services.product_composition import known_by, part_called
from backend.app.services.product_skus import SkuRow, conflicts, resolve

#: Kinds of combinations told apart at once. Above it what closes is named part by part, without asking
#: whether the combination was open before; no product of a farm comes near.
_MOST_CELLS = 400_000


@dataclass(frozen=True)
class GroupView:
    id: int
    name: str
    options: tuple[tuple[int, str], ...]  # (id, name), in order
    default: int | None
    strict: bool = False  # «every value needs its own part»
    theirs: tuple[str, ...] = ()  # a DrukArmy code's own group: the trait's names


@dataclass(frozen=True)
class PartView:
    """A part, under the names ``line_composition`` reads."""

    id: int
    name: str
    name_key: str
    kind: str
    qty_per_unit: int
    bound: Mapping[int, frozenset[int]]
    own_counts: Mapping[int, int]
    aliases: tuple[str, ...] = ()
    sort_order: int = 0
    ignored: bool = False
    extra_percent: float = 0
    sliced: bool = False
    in_use: bool = False  # ordered, or it has moved in stock


@dataclass(frozen=True)
class CodeView:
    """A DrukArmy code of the product."""

    id: int
    code: str
    group_id: int | None
    options: frozenset[int]


@dataclass(frozen=True)
class Side:
    id: int
    name: str
    catalogue: bool
    groups: tuple[GroupView, ...]
    parts: tuple[PartView, ...]
    skus: tuple[SkuRow, ...] = ()
    codes: tuple[CodeView, ...] = ()


@dataclass(frozen=True)
class MergeMap:
    """What each number of the second becomes; its own – it moves as it is."""

    source_id: int
    target_id: int
    groups: Mapping[int, int]
    options: Mapping[int, int]
    parts: Mapping[int, int]
    source_standard: Mapping[int, int]  # a group of the second → the option it reads where none is chosen
    source_standing: Mapping[int, int]  # a group only the first has → the option all of the second is
    target_standing: Mapping[int, int]  # a group that moves → the option all of the first is

    def choices(self, of: Mapping[int, int]) -> dict[int, int]:
        """What a line or a position of the second has chosen, in the first. Every group is named: where it
        only read the second's standard, the first's is another one."""
        chosen = {**self.source_standard, **of}
        moved = {self.groups.get(group, group): self.options.get(option, option) for group, option in chosen.items()}
        return {**moved, **self.source_standing}


@dataclass(frozen=True)
class GroupMove:
    id: int
    name: str
    default: int


@dataclass(frozen=True)
class OptionMove:
    """An option that is new in a group of the first, or stands in a group that moves; in order."""

    id: int
    group_id: int
    name: str


@dataclass(frozen=True)
class PartAfter:
    part_id: int
    qty_per_unit: int
    bound: Mapping[int, frozenset[int]]
    own_counts: Mapping[int, int]


@dataclass(frozen=True)
class SkuMove:
    """Where a SKU of the second goes. ``options`` – none: it is the first's own; None: it goes, for
    ``place_taken`` (the set has a SKU), ``changes_first`` (a combination of the first would read another
    one) or ``ambiguous``. In the order they are placed."""

    id: int
    sku: str
    options: frozenset[int] | None
    reason: str | None


@dataclass(frozen=True)
class CodeMove:
    """What a DrukArmy code of either product stands for after the merge."""

    id: int
    group_id: int | None
    options: frozenset[int]


@dataclass(frozen=True)
class Problem:
    """What the person can put right. ``unanswered``, ``name_empty``, ``name_taken``, ``two_into_one``."""

    code: str
    field: str  # "standing:11"


@dataclass(frozen=True)
class Refusal:
    """What no answer puts right. ``itself``, ``first_not_catalogue``, ``not_counted``, ``names_of_two``."""

    code: str
    first: tuple[int, ...] = ()  # parts it is about
    second: tuple[int, ...] = ()


@dataclass(frozen=True)
class Difference:
    """What a new order will get otherwise than before.

    ``count`` – a combination of the second; ``enters_first`` – a new part in what the first sells;
    ``extra`` – the percentages of a pair; ``closed`` – no longer to be ordered, ``reason`` as
    ``availability`` says it; ``unmarked`` – a group that no longer asks for a part of each option.
    ``where``: the options it holds for, by group; a group it holds in whole is left out.
    """

    kind: str
    part_id: int | None = None
    group_id: int | None = None
    option_id: int | None = None
    where: tuple[tuple[int, tuple[int, ...]], ...] = ()
    was: float | None = None
    will: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class MergePlan:
    """``answers`` – every question that is asked, with its answer as far as anybody knows it, and
    ``because`` why BamDude suggests its own. ``map`` and what follows it is empty while there are
    ``problems`` or ``refusals``."""

    answers: MergeAnswers
    because: Mapping[str, str]
    asked: Mapping[str, tuple[int, ...]]
    forced: Mapping[int, int]
    problems: tuple[Problem, ...] = ()
    refusals: tuple[Refusal, ...] = ()
    map: MergeMap | None = None
    groups: tuple[GroupMove, ...] = ()
    options: tuple[OptionMove, ...] = ()
    unmarked: tuple[int, ...] = ()
    parts: tuple[PartAfter, ...] = ()  # of every part the merge changes
    skus: tuple[SkuMove, ...] = ()
    codes: tuple[CodeMove, ...] = ()
    differences: tuple[Difference, ...] = ()

    def numbered(self, made: Mapping[int, int]) -> MergePlan:
        """The plan with the numbers the options still to be made have got."""

        def real(option: int | None) -> int | None:
            return made.get(option, option)

        def of(options: Mapping[int, int]) -> dict[int, int]:
            return {group: real(option) for group, option in options.items()}

        m = self.map
        return replace(
            self,
            map=replace(m, source_standing=of(m.source_standing), target_standing=of(m.target_standing)),
            groups=tuple(replace(group, default=real(group.default)) for group in self.groups),
            options=tuple(replace(option, id=real(option.id)) for option in self.options),
            parts=tuple(
                replace(
                    part,
                    bound={g: frozenset(map(real, options)) for g, options in part.bound.items()},
                    own_counts={real(o): n for o, n in part.own_counts.items()},
                )
                for part in self.parts
            ),
            skus=tuple(
                sku if sku.options is None else replace(sku, options=frozenset(map(real, sku.options)))
                for sku in self.skus
            ),
            codes=tuple(replace(code, options=frozenset(map(real, code.options))) for code in self.codes),
            differences=tuple(
                replace(
                    one,
                    option_id=real(one.option_id),
                    where=tuple((g, tuple(map(real, options))) for g, options in one.where),
                )
                for one in self.differences
            ),
        )


def suggest(first: Side, second: Side, answers: MergeAnswers) -> tuple[MergeAnswers, dict[str, str]]:
    """Every question with its answer – the person's, else BamDude's – and why BamDude's is that one.
    What nobody knows is left out, and so is an answer nobody asked for."""
    asked = _Questions(first, second, answers)
    return asked.answers, asked.because


def plan(first: Side, second: Side, answers: MergeAnswers) -> MergePlan:
    if first.id == second.id:
        nothing = dict.fromkeys(_POINTS, ())
        return MergePlan(MergeAnswers(), {}, nothing, {}, refusals=(Refusal("itself"),))
    asked = _Questions(first, second, answers)
    done = MergePlan(
        asked.answers, asked.because, asked.asked, asked.forced, tuple(asked.problems()), tuple(asked.refusals())
    )
    return done if done.problems or done.refusals else _Merged(first, second, asked).into(done)


# --- the questions --------------------------------------------------------------------------

_POINTS = ("groups", "options", "standing", "first_as", "parts", "first_only")
_FIELD = {"groups": "group", "options": "option", "parts": "part"}


def _field(point: str, number: int) -> str:
    return f"{_FIELD.get(point, point)}:{number}"


def _only(found: Iterable) -> object | None:
    """The one there is; of several – none."""
    found = list(found)
    return found[0] if len(found) == 1 else None


def _counted(part: PartView) -> bool:
    return not part.ignored and part.qty_per_unit > 0


def _name(answer: MergeTo) -> str:
    return (answer.name or "").strip()


class _Questions:
    """What there is to answer, the answers, and what is wrong with them. A group with no options is
    in no combination, and nothing is asked about it."""

    def __init__(self, first: Side, second: Side, given: MergeAnswers) -> None:
        self.first, self.second, self.given = first, second, given
        self.ours = {group.id: group for group in first.groups if group.options}
        self.theirs = {group.id: group for group in second.groups if group.options}
        self.answers, self.because = MergeAnswers(), {}
        self.forced, self.clashes = self._forced()
        self._parts()
        self._groups()
        self._options()
        self._standing()
        self._first_only()
        self.asked = {
            "groups": tuple(self.theirs),
            "options": tuple(option for group in self.theirs.values() for option, _ in group.options),
            "standing": tuple(self._alone()),
            "first_as": tuple(self._moving()),
            "parts": tuple(part.id for part in second.parts),
            "first_only": tuple(self.answers.first_only),
        }

    # Parts.

    def _forced(self) -> tuple[dict[int, int], list[Refusal]]:
        """An object's name on a plate, like a purchased part's, belongs to one part of a product: a name
        both have makes their parts one."""
        ours = {key: part for part in self.first.parts for key in known_by(part)}
        met = {part.id: sorted({ours[key].id for key in known_by(part) if key in ours}) for part in self.second.parts}
        kinds = {part.id: part.kind for part in (*self.first.parts, *self.second.parts)}
        clashes = [Refusal("names_of_two", tuple(found), (part,)) for part, found in met.items() if len(found) > 1]
        one = defaultdict(list)
        for part, found in met.items():
            if len(found) == 1:
                one[found[0]].append(part)
        clashes += [
            Refusal("names_of_two", (part,), tuple(found))
            for part, found in one.items()
            if len(found) > 1 or kinds[found[0]] != kinds[part]
        ]
        return {found[0]: part for part, found in one.items()}, clashes

    def _parts(self) -> None:
        ours = {part.id: part for part in self.first.parts}
        chosen: dict[int, int | None] = dict(self.forced)
        self.because |= {_field("parts", part): "same_name" for part in self.forced}
        for part in self.second.parts:
            if part.id in self.given.parts and part.id not in chosen:
                to = self.given.parts[part.id]
                if to is None or (to in ours and ours[to].kind == part.kind):
                    chosen[part.id] = to
        free = [part for part in self.first.parts if part.kind == "printed" and part.id not in set(chosen.values())]
        looks = defaultdict(list)
        for part in self.second.parts:
            if part.id not in chosen and part.kind == "printed":
                if (like := part_called(free, known_by(part))) is not None:
                    looks[like.id].append(part.id)
        for to, parts in looks.items():
            if len(parts) == 1:
                chosen[parts[0]] = to
                self.because[_field("parts", parts[0])] = "file_name"
        self.answers.parts = {part.id: chosen.get(part.id) for part in self.second.parts}

    # Groups and options.

    def _groups(self) -> None:
        chosen = {
            group: answer
            for group in self.theirs
            if (answer := self.given.groups.get(group)) is not None and (answer.to is None or answer.to in self.ours)
        }

        def shares(ours: GroupView, theirs: GroupView) -> bool:
            names = {variant_key(name) for _, name in ours.options}
            return any(variant_key(name) in names for _, name in theirs.options)

        def called(ours: GroupView, theirs: GroupView) -> bool:
            return bare_name(ours.name) == bare_name(theirs.name)

        def only_shares(ours: GroupView, theirs: GroupView) -> bool:
            """«Yes» and «no» are in many a group: one that is called like another is left to it."""
            others = [group for group in self.theirs.values() if group.id not in chosen]
            free = [group for group in self.ours.values() if group.id not in {a.to for a in chosen.values()}]
            named = any(called(ours, group) for group in others) or any(called(group, theirs) for group in free)
            return shares(ours, theirs) and not named

        def trait(ours: GroupView, theirs: GroupView) -> bool:
            return bare_name(ours.name) in theirs.theirs or bare_name(theirs.name) in ours.theirs

        rules: list[tuple[str, Callable[[GroupView, GroupView], bool]]] = [
            ("same_name", lambda ours, theirs: called(ours, theirs) and shares(ours, theirs)),
            ("same_option", only_shares),
            ("same_name", called),
            ("trait", trait),
        ]
        for why, fits in rules:  # the surer rule asks every group before the next one does
            for group in self.theirs.values():
                if group.id in chosen:
                    continue
                taken = {answer.to for answer in chosen.values()}
                like = _only(ours for ours in self.ours.values() if ours.id not in taken and fits(ours, group))
                if like is not None:
                    chosen[group.id] = MergeTo(to=like.id)
                    self.because[_field("groups", group.id)] = why
        self.answers.groups = {
            group.id: _named(chosen.get(group.id) or MergeTo(), group.name) for group in self.theirs.values()
        }

    def _options(self) -> None:
        for group in self.theirs.values():
            target = self.ours.get(self.answers.groups[group.id].to)
            there = dict(target.options) if target else {}
            given = {
                option: answer
                for option, _ in group.options
                if (answer := self.given.options.get(option)) is not None and (answer.to is None or answer.to in there)
            }
            taken = {answer.to for answer in given.values()}
            for option, name in group.options:
                answer = given.get(option)
                if answer is None:
                    same = (to for to, word in there.items() if variant_key(word) == variant_key(name))
                    to = next((to for to in same if to not in taken), None)
                    if to is not None:
                        self.because[_field("options", option)] = "same_name"
                    answer = MergeTo(to=to)
                self.answers.options[option] = _named(answer, name)

    def _alone(self) -> list[int]:
        """The groups only the first has."""
        taken = {answer.to for answer in self.answers.groups.values()}
        return [group for group in self.ours if group not in taken]

    def _moving(self) -> list[int]:
        """The second's groups that become new ones."""
        return [group for group in self.theirs if self.answers.groups[group].to is None]

    def _standing(self) -> None:
        became = defaultdict(set)
        for option, answer in self.answers.options.items():
            became[option] = {answer.to} - {None}
        pairs = self.answers.parts
        back = {ours: theirs for theirs, ours in pairs.items() if ours is not None}
        met_ours: dict[int, set[int]] = {}  # a group of the first the second has too → the options they share
        met_theirs: dict[int, set[int]] = {}
        for group in self.theirs.values():
            if (to := self.answers.groups[group.id].to) is not None:
                met_ours[to] = set().union(*(became[option] for option, _ in group.options))
                met_theirs[group.id] = {option for option, _ in group.options if became[option]}
        for number in self._alone():
            group = self.ours[number]
            self._what_it_is(
                "standing",
                group,
                lambda group=group: self._by_sku(group),
                lambda group=group: _alike(self.first, group, self.second, pairs, met_ours),
            )
        for number in self._moving():
            group = self.theirs[number]
            self._what_it_is(
                "first_as", group, lambda group=group: _alike(self.second, group, self.first, back, met_theirs)
            )

    def _what_it_is(self, point: str, group: GroupView, *ways: Callable[[], int | None]) -> None:
        """Which option of ``group`` all of the other product is."""
        found: dict[int, MergeTo] = getattr(self.answers, point)
        answer = getattr(self.given, point).get(group.id)
        if answer is not None and (answer.to is None or answer.to in dict(group.options)):
            found[group.id] = _named(answer, "")
            return
        for way, why in zip(ways, ("sku", "same_parts") if len(ways) == 2 else ("same_parts",), strict=True):
            if (option := way()) is not None:
                found[group.id] = MergeTo(to=option)
                self.because[_field(point, group.id)] = why
                return

    def _by_sku(self, group: GroupView) -> int | None:
        """The option the first's SKU stands on that is a code of the second."""
        codes = {sku_key(code.code) for code in self.second.codes}
        rows = [row.options for row in self.first.skus if sku_key(row.sku) in codes]
        return _only({option for options in rows for option, _ in group.options if option in options})

    # The parts only the first has.

    def _grows(self) -> set[int]:
        """The groups that get an option for what the first does not sell, as far as it is known."""
        found = set()
        for group in self.theirs.values():
            if (to := self.answers.groups[group.id].to) is not None:
                if any(self.answers.options[option].to is None for option, _ in group.options):
                    found.add(to)
            else:
                first = self.answers.first_as.get(group.id)
                if len(group.options) > 1 or (first is not None and first.to is None):
                    found.add(group.id)
        return found | {group for group, answer in self.answers.standing.items() if answer.to is None}

    def _first_only(self) -> None:
        paired, grows = set(self.answers.parts.values()), self._grows()
        for part in self.first.parts:
            if part.id in paired or not _counted(part) or grows <= part.bound.keys():
                continue
            enters = self.given.first_only.get(part.id)
            if enters is None:
                enters = part.kind == "purchased"
                self.because[_field("first_only", part.id)] = part.kind
            self.answers.first_only[part.id] = enters

    # What is wrong.

    def problems(self) -> Iterator[Problem]:
        answers = self.answers
        for point in ("groups", "options", "parts"):
            taken = set(self.forced.values()) if point == "parts" else set()
            for number, answer in getattr(answers, point).items():
                to = answer if point == "parts" else answer.to
                if to is None or number in self.forced and point == "parts":
                    continue
                if to in taken:
                    yield Problem("two_into_one", _field(point, number))
                taken.add(to)
        for point, asked in (("standing", self._alone()), ("first_as", self._moving())):
            for number in asked:
                if number not in getattr(answers, point):
                    yield Problem("unanswered", _field(point, number))

        taken = {variant_key(group.name) for group in self.first.groups}
        yield from self._names(taken, [("groups", number, answers.groups[number]) for number in self._moving()])
        for group in self.ours.values():
            new = [
                ("options", option, answers.options[option])
                for theirs in self.theirs.values()
                if answers.groups[theirs.id].to == group.id
                for option, _ in theirs.options
            ]
            if group.id in answers.standing:
                new.append(("standing", group.id, answers.standing[group.id]))
            yield from self._names({variant_key(name) for _, name in group.options}, new)
        for number in self._moving():
            new = [("options", option, answers.options[option]) for option, _ in self.theirs[number].options]
            if number in answers.first_as:
                new.append(("first_as", number, answers.first_as[number]))
            yield from self._names(set(), new)

    @staticmethod
    def _names(taken: set[str], new: Iterable[tuple[str, int, MergeTo]]) -> Iterator[Problem]:
        for point, number, answer in new:
            if answer.to is not None:
                continue
            if not (key := variant_key(_name(answer))):
                yield Problem("name_empty", _field(point, number))
            elif key in taken:
                yield Problem("name_taken", _field(point, number))
            taken.add(key)

    def refusals(self) -> Iterator[Refusal]:
        if not self.first.catalogue:
            yield Refusal("first_not_catalogue")
        yield from self.clashes
        ours = {part.id: part for part in self.first.parts}
        used = [
            (to, part.id)
            for part in self.second.parts
            if part.in_use and (to := self.answers.parts[part.id]) is not None and ours[to].ignored
        ]
        if used:
            yield Refusal("not_counted", *(tuple(ids) for ids in zip(*used, strict=True)))


def _named(answer: MergeTo, name: str) -> MergeTo:
    """An answer with the name of what is new; a name nobody gave is the thing's own."""
    if answer.to is not None:
        return MergeTo(to=answer.to)
    return MergeTo(name=name if answer.name is None else answer.name)


def _alike(
    whose: Side, group: GroupView, other: Side, pairs: Mapping[int, int | None], met: Mapping[int, set[int]]
) -> int | None:
    """The only option of ``group`` whose printed parts are those of all of ``other``. ``met`` – the
    groups both have, with the options of ``whose`` the other has too."""
    theirs = {pairs.get(part.id) for part in other.parts if part.kind == "printed" and _counted(part)}
    if not theirs or None in theirs:
        return None

    def with_option(option: int) -> set[int]:
        return {
            part.id
            for part in whose.parts
            if part.kind == "printed"
            and _counted(part)
            and option in part.bound.get(group.id, {option})
            and all(number not in part.bound or part.bound[number] & shared for number, shared in met.items())
        }

    return _only(option for option, _ in group.options if with_option(option) == theirs)


# --- the product after the merge ----------------------------------------------------------------


@dataclass(frozen=True)
class _Group:
    """A group of the first after the merge; the words are the module's."""

    id: int
    options: tuple[int, ...]
    old: frozenset[int]
    theirs: frozenset[int]
    strict: bool
    new: frozenset[int] = field(init=False)
    whole: frozenset[int] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "whole", frozenset(self.options))
        object.__setattr__(self, "new", self.whole - self.old)


Box = tuple[frozenset[int], ...]  # options of one group after another
Pool = Callable[[_Group], frozenset[int]]


def _sold(group: _Group) -> frozenset[int]:
    return group.old


def _taken(group: _Group) -> frozenset[int]:
    return group.theirs


def _joined(boxes: Iterable[Box]) -> list[Box]:
    """Boxes that differ in one group only are one."""
    found = list(boxes)
    for at in range(len(found[0]) if found else 0):
        beside: dict[Box, frozenset[int]] = {}
        for box in found:
            rest = (*box[:at], *box[at + 1 :])
            beside[rest] = beside.get(rest, frozenset()) | box[at]
        found = [(*rest[:at], options, *rest[at:]) for rest, options in beside.items()]
    return found


def _apart_from(rows: Sequence[frozenset[int]], groups: Sequence[frozenset[int]]) -> bool:
    """Is there a choice, one option of each of ``groups``, that holds none of ``rows``?"""
    if any(not row for row in rows):
        return False
    if not rows or not groups:
        return True
    group, others = groups[0], groups[1:]
    named = set().union(*rows) & group
    if group - named:
        return _apart_from([row for row in rows if row.isdisjoint(group)], others)
    return any(
        _apart_from([row - {option} for row in rows if row.isdisjoint(group - {option})], others)
        for option in sorted(group)
    )


def _count(part: PartView | None, chosen: set[int]) -> int:
    return standard_per(part, chosen) if part is not None and in_kit(part.bound, chosen) else 0


class _Merged:
    def __init__(self, first: Side, second: Side, asked: _Questions) -> None:
        self.first, self.second, self.answers = first, second, asked.answers
        numbers = iter(range(-1, -1_000_000, -1))
        groups: dict[int, int] = {}
        options: dict[int, int] = {}
        ours = {group.id: [option for option, _ in group.options] for group in asked.ours.values()}
        theirs: dict[int, list[int]] = {}
        moves: list[GroupMove] = []
        made: list[OptionMove] = []

        def standing(answer: MergeTo, group: int) -> int:
            if answer.to is not None:
                return answer.to
            option = OptionMove(next(numbers), group, _name(answer))
            made.append(option)
            return option.id

        target_standing: dict[int, int] = {}
        for group in asked.theirs.values():
            to = self.answers.groups[group.id]
            groups[group.id] = target = group.id if to.to is None else to.to
            if to.to is None:
                target_standing[target] = first_as = standing(self.answers.first_as[group.id], target)
                moves.append(GroupMove(target, _name(to), first_as))
                ours[target] = [first_as] if first_as < 0 else []
            for option, _ in group.options:
                answer = self.answers.options[option]
                options[option] = became = option if answer.to is None else answer.to
                if answer.to is None:
                    made.append(OptionMove(option, target, _name(answer)))
                    ours[target].append(option)
                theirs.setdefault(target, []).append(became)
        source_standing: dict[int, int] = {}
        for group, answer in self.answers.standing.items():
            source_standing[group] = option = standing(answer, group)
            theirs[group] = [option]
            if option < 0:
                ours[group].append(option)
        self.map = MergeMap(
            source_id=second.id,
            target_id=first.id,
            groups=groups,
            options=options,
            parts={part: part if to is None else to for part, to in self.answers.parts.items()},
            source_standard={group.id: group.default for group in second.groups if group.default is not None},
            source_standing=source_standing,
            target_standing=target_standing,
        )
        self.moves, self.made = tuple(moves), tuple(made)
        had = {group.id: frozenset(option for option, _ in group.options) for group in first.groups}
        marked = {group.id for group in (*first.groups, *second.groups) if group.strict}
        self.groups = [
            _Group(
                id=group,
                options=tuple(found),
                old=had.get(group) or frozenset({target_standing[group]}),
                theirs=frozenset(theirs[group]),
                strict=group in marked,
            )
            for group, found in ours.items()
        ]

    def into(self, done: MergePlan) -> MergePlan:
        pairs = {to: part for part, to in self.map.parts.items() if part != to}  # the first's → the second's
        theirs = {part.id: self._translated(part) for part in self.second.parts}
        last = max((part.sort_order for part in self.first.parts), default=0) + 1
        was: list[tuple[PartView | None, PartView | None]] = []  # what the part was in the first and in the second
        after: list[PartView] = []
        for part in self.first.parts:
            other = theirs.get(pairs.get(part.id))
            was.append((part, other))
            after.append(self._pair(part, other) if other is not None else self._first_only(part))
        for part in self.second.parts:
            if self.map.parts[part.id] == part.id:
                was.append((None, theirs[part.id]))
                after.append(self._new(replace(theirs[part.id], sort_order=last + part.sort_order)))
        raw = {part.id: part for part in (*self.first.parts, *self.second.parts)}
        changed = tuple(
            PartAfter(part.id, part.qty_per_unit, dict(part.bound), dict(part.own_counts))
            for part in after
            if (part.qty_per_unit, part.bound, part.own_counts)
            != (raw[part.id].qty_per_unit, raw[part.id].bound, raw[part.id].own_counts)
        )
        unmarked = self._unmarked(after)
        return replace(
            done,
            map=self.map,
            groups=self.moves,
            options=self.made,
            unmarked=unmarked,
            parts=changed,
            skus=tuple(self._skus()),
            codes=tuple(self._codes()),
            differences=tuple(dict.fromkeys(self._differences(was, after, unmarked))),
        )

    # The kits.

    def _translated(self, part: PartView) -> PartView:
        """A part of the second in the numbers of the first; not bound in a group it did not know."""
        options = self.map.options
        return replace(
            part,
            bound={
                self.map.groups[group]: frozenset(options[option] for option in bound)
                for group, bound in part.bound.items()
            },
            own_counts={options[option]: n for option, n in part.own_counts.items()},
        )

    def _new(self, part: PartView) -> PartView:
        return replace(part, bound=self._as_theirs(part))

    def _as_theirs(self, part: PartView) -> dict[int, frozenset[int]]:
        """Just where the second had it."""
        return {
            group.id: part.bound.get(group.id, group.theirs)
            for group in self.groups
            if group.id in part.bound or group.theirs != group.whole
        }

    def _as_it_was(self, part: PartView) -> dict[int, frozenset[int]]:
        """Just where the first had it, and in no option that is new."""
        return {
            group.id: part.bound.get(group.id, group.old)
            for group in self.groups
            if group.id in part.bound or group.new
        }

    def _first_only(self, part: PartView) -> PartView:
        return part if self.answers.first_only.get(part.id, True) else replace(part, bound=self._as_it_was(part))

    def _pair(self, ours: PartView, theirs: PartView) -> PartView:
        ours = replace(ours, sliced=ours.sliced or theirs.sliced)
        if ours.ignored:
            return ours
        if ours.qty_per_unit == 0:
            return self._pair_out_of_the_kit(ours, theirs)
        if theirs.qty_per_unit == 0:
            return replace(ours, bound=self._as_it_was(ours))
        bound = {}
        for group in self.groups:
            both = ours.bound.get(group.id, group.old) | (theirs.bound.get(group.id, group.theirs) & group.new)
            if group.id in ours.bound or both != group.whole:
                bound[group.id] = both
        return self._with_counts(replace(ours, bound=bound), theirs)

    def _pair_out_of_the_kit(self, ours: PartView, theirs: PartView) -> PartView:
        """It enters only new options: in one group nothing but those, and no kit of the first has it."""
        if theirs.qty_per_unit == 0:
            return ours
        bound = self._as_theirs(theirs)
        new = [group for group in self.groups if theirs.bound.get(group.id, group.theirs) & group.new]
        only = next((group for group in new if group.theirs <= group.new), new[0] if new else None)
        if only is None:
            return ours
        bound[only.id] = theirs.bound.get(only.id, only.theirs) & only.new
        left = set().union(*bound.values())
        own = {option: n for option, n in theirs.own_counts.items() if option in left}
        return replace(ours, qty_per_unit=theirs.qty_per_unit, bound=bound, own_counts=own)

    def _with_counts(self, part: PartView, theirs: PartView) -> PartView:
        """The pair with the second's count beside the new options, where one group can say it."""
        if self._counts_as(part, theirs):
            return part
        said = part.own_counts or theirs.own_counts
        if said:
            tried = [group for group in self.groups if not group.whole.isdisjoint(said)]
        else:
            new = [group for group in self.groups if group.new]
            tried = sorted(new, key=lambda group: not group.theirs <= group.new)  # stable: in order otherwise
        for group in tried:
            bound = {**part.bound, group.id: part.bound.get(group.id, group.whole)}
            own = dict(part.own_counts)
            for option in bound[group.id] & group.new:
                counts = self._counts_at(theirs, group, option)
                if len(counts) != 1:
                    break
                if (n := counts.pop()) != part.qty_per_unit:
                    own[option] = n
            else:
                counted = replace(part, bound=bound, own_counts=own)
                if self._counts_as(counted, theirs):
                    return counted
        return part

    def _counts_at(self, theirs: PartView, at: _Group, option: int) -> set[int]:
        """What the second counts with the option, over its other choices."""
        for group in self.groups:
            if theirs.own_counts and not group.whole.isdisjoint(theirs.own_counts):
                options = {option} if group is at else theirs.bound[group.id]
                return {standard_per(theirs, {one}) for one in options}
        return {theirs.qty_per_unit}

    def _counts_as(self, part: PartView, theirs: PartView) -> bool:
        """Does every combination of the second with a new option count the pair as it did?"""
        known = [group for group in self.groups if group.id in part.bound or group.id in theirs.bound]
        elsewhere = any(group.theirs & group.new for group in self.groups if group not in known)
        for cell in self._cells(known, _taken, (part, theirs), new=True):
            if elsewhere or any(options <= group.new for group, options in zip(known, cell, strict=True)):
                chosen = {min(options) for options in cell}
                now, was = _count(part, chosen), _count(theirs, chosen)
                if now and was and now != was:
                    return False
        return True

    def _cells(
        self, groups: Sequence[_Group], pool: Pool, parts: Iterable[PartView | None], new: bool = False
    ) -> Iterator[Box]:
        """The combinations of ``groups``; options none of ``parts`` tells apart are taken together."""
        kinds = []
        for group in groups:
            alike = defaultdict(list)
            told = [(part.bound.get(group.id, group.whole), part.own_counts) for part in parts if part is not None]
            within = pool(group)
            for option in group.options:
                if option in within:
                    key = [(option in bound, own.get(option)) for bound, own in told]
                    alike[(new and option in group.new, *key)].append(option)
            kinds.append([frozenset(options) for options in alike.values()])
        return every(*kinds)

    # SKUs and codes.

    def _skus(self) -> Iterator[SkuMove]:
        """Each on what its options became, on what all of the second is, and on the only option of a group
        that has one: «1000» is «Fragmentation, 1000» here. The larger sets first – a row of both tells two
        smaller ones apart."""
        at = {option: group.id for group in self.groups for option in group.options}
        alone = {self.map.options[group.options[0][0]] for group in self.second.groups if len(group.options) == 1}
        always = alone | set(self.map.source_standing.values())
        placed = list(self.first.skus)
        for row in sorted(self.second.skus, key=lambda row: (-len(row.options), row.id)):
            options = frozenset({self.map.options[option] for option in row.options} | always)
            new = SkuRow(row.id, row.sku, options, {option: at[option] for option in options})
            if any(options == other.options for other in placed):
                reason = "place_taken"
            elif set(conflicts([*placed, new])) - set(conflicts(placed)):
                reason = "ambiguous"
            elif self._changes_first(new, placed):
                reason = "changes_first"
            else:
                placed.append(new)
                yield SkuMove(row.id, row.sku, options, None)
                continue
            yield SkuMove(row.id, row.sku, None, reason)

    def _changes_first(self, new: SkuRow, placed: Sequence[SkuRow]) -> bool:
        """Would a combination of the first that has a SKU read ``new``? ``placed`` do not conflict with it,
        so it is read where every other row that matches is within it: what is asked is whether there is
        such a combination."""
        sold = set().union(*(group.old for group in self.groups))
        if not new.options <= sold or resolve(self.first.skus, new.options) is None:
            return False
        rest = [row.options - new.options for row in placed if not row.options <= new.options]
        free = [group for group in self.groups if new.options.isdisjoint(group.old)]
        # An option of another choice in a group ``new`` names is never chosen beside it.
        within = new.options.union(*(group.old for group in free))
        return _apart_from([options for options in rest if options <= within], [group.old for group in free])

    def _codes(self) -> Iterator[CodeMove]:
        first_is = set(self.map.target_standing.values())
        for code in self.first.codes:
            yield CodeMove(code.id, code.group_id, code.options | first_is)
        groups = {code.group_id for code in self.first.codes} | self.map.target_standing.keys()
        for code in self.second.codes:
            to = self.map.groups.get(code.group_id)
            options = {self.map.options[option] for option in code.options if option in self.map.options}
            yield CodeMove(
                code.id, to if to in groups else None, frozenset(options | set(self.map.source_standing.values()))
            )

    # What differs.

    def _where(self, groups: Sequence[_Group], box: Box, pool: Pool) -> tuple[tuple[int, tuple[int, ...]], ...]:
        named = {group.id: options for group, options in zip(groups, box, strict=True)}
        return tuple(
            (group.id, tuple(option for option in group.options if option in options))
            for group in self.groups
            if (options := named.get(group.id, pool(group))) != group.whole
        )

    def _differences(
        self,
        was: Sequence[tuple[PartView | None, PartView | None]],
        after: Sequence[PartView],
        unmarked: tuple[int, ...],
    ) -> Iterator[Difference]:
        entered = [
            one
            for (ours, _), part in zip(was, after, strict=True)
            if ours is None
            for one in self._changes("enters_first", None, part, _sold)
        ]
        yield from entered
        for (_, theirs), part in zip(was, after, strict=True):
            yield from self._changes("count", theirs, part, _taken)
        for (ours, theirs), part in zip(was, after, strict=True):
            if ours and theirs and part.kind == "printed" and _counted(theirs) and _counted(part):
                if ours.extra_percent != theirs.extra_percent:
                    yield Difference("extra", part_id=part.id, was=theirs.extra_percent, will=ours.extra_percent)
        for number in unmarked:
            yield Difference("unmarked", group_id=number)
        if self.groups or self.first.groups:
            strict = {group.id for group in self.groups if group.strict} - set(unmarked)
            firsts = {group.id for group in self.first.groups if group.strict} if self.first.groups else None
            seconds = {self.map.groups[group.id] for group in self.second.groups if group.strict and group.options}
            theirs = [part for _, part in was if part is not None]
            if entered or firsts is None:  # nothing else can shut what the first sells
                yield from self._closed(self.first.parts, firsts, after, strict, _sold)
            yield from self._closed(theirs, seconds if self.second.groups else None, after, strict, _taken)

    def _changes(self, kind: str, was: PartView | None, will: PartView, pool: Pool) -> Iterator[Difference]:
        groups = [group for group in self.groups if group.id in will.bound or (was and group.id in was.bound)]
        found: dict[tuple[int, int], list[Box]] = defaultdict(list)
        for cell in self._cells(groups, pool, (was, will)):
            chosen = {min(options) for options in cell}
            counts = _count(was, chosen), _count(will, chosen)
            if counts[0] != counts[1]:
                found[counts].append(cell)
        for (before, now), boxes in found.items():
            for box in _joined(boxes):
                yield Difference(kind, part_id=will.id, where=self._where(groups, box, pool), was=before, will=now)

    def _unmarked(self, after: Sequence[PartView]) -> tuple[int, ...]:
        """The groups whose mark did nothing before and would shut something the first sells."""
        found = []
        for group in self.groups:
            if not group.strict or any(_counted(part) and group.id in part.bound for part in self.first.parts):
                continue
            named = _Kit([part for part in after if _counted(part) and group.id in part.bound])
            if named.parts and named.may_be_empty(self.groups, _sold):
                found.append(group.id)
        return tuple(found)

    def _closed(
        self,
        before: Sequence[PartView],
        strict_before: set[int] | None,  # None – a product without variants: nothing was ever asked of it
        after: Sequence[PartView],
        strict: set[int],
        pool: Pool,
    ) -> Iterator[Difference]:
        """The combinations of ``pool`` that were open and are not."""
        was, now = _Kit.judged(before, strict_before or set()), _Kit.judged(after, strict)
        if not now.parts:
            return
        kinds = []
        for group in self.groups:
            alike = defaultdict(list)
            for option in group.options:
                if option in pool(group):
                    alike[was.mask(group.id, option), now.mask(group.id, option)].append(option)
            kinds.append([(*masks, frozenset(options)) for masks, options in alike.items()])
        if math.prod(map(len, kinds)) > _MOST_CELLS:
            yield from self._closed_roughly(now, pool)
            return
        cells: list[tuple[int, int, Box]] = [(was.all, now.all, ())]
        for kind in kinds[:-1]:
            cells = [(b & x, a & y, (*box, options)) for b, a, box in cells for x, y, options in kind]
        found: dict[tuple, list[Box]] = defaultdict(list)
        for b, a, box in cells:
            for x, y, options in kinds[-1] if kinds else ():
                kit = a & y
                if now.open(kit) or (strict_before is not None and not was.open(b & x)):
                    continue
                cell = (*box, options)
                for part in now.parts_of(kit & now.unsliced):
                    found["part_not_sliced", part.id, None, None].append(cell)
                if any(not kit & named for named in now.named.values()):
                    for reason, those in self._without_part(now, strict, cell):
                        found[reason].append(those)
        for (reason, part, group, option), boxes in found.items():
            for box in _joined(boxes):
                where = self._where(self.groups, box, pool)
                yield Difference("closed", part, group, option, where, reason=reason)

    def _without_part(self, now: _Kit, strict: set[int], box: Box) -> Iterator[tuple[tuple, Box]]:
        """An option with no part of its own, in ``availability``'s own words. Options taken together are
        each a reason of its own."""
        chosen = {group.id: min(options) for group, options in zip(self.groups, box, strict=True)}
        for reason in availability(now.parts, chosen, {part.id for part in now.parts}, strict):
            at = next(i for i, group in enumerate(self.groups) if group.id == reason.group_id)
            for option in box[at]:
                yield (reason.code, None, reason.group_id, option), (*box[:at], frozenset({option}), *box[at + 1 :])

    def _closed_roughly(self, now: _Kit, pool: Pool) -> Iterator[Difference]:
        for part in now.parts_of(now.unsliced):
            for one in self._changes("closed", None, part, pool):
                yield replace(one, was=None, will=None, reason="part_not_sliced")
        for group in self.groups:
            if group.id in now.named:
                named = set().union(*(part.bound.get(group.id, ()) for part in now.parts))
                for option in group.options:
                    if option in pool(group) and option not in named:
                        where = ((group.id, (option,)),)
                        yield Difference("closed", None, group.id, option, where, reason="option_without_part")


class _Kit:
    """Which of some parts are in a kit, as bits of a number: a combination is an *and* of its options."""

    def __init__(self, parts: Sequence[PartView]) -> None:
        self.parts = list(parts)
        self.all = (1 << len(self.parts)) - 1
        self.unsliced = 0
        self.named: dict[int, int] = {}

    @classmethod
    def judged(cls, parts: Sequence[PartView], strict: set[int]) -> _Kit:
        """With the parts that decide whether a combination may be ordered (``availability``)."""

        def unsliced(part: PartView) -> bool:
            return part.kind == "printed" and not part.sliced

        found = cls([part for part in parts if _counted(part) and (unsliced(part) or strict & part.bound.keys())])
        for i, part in enumerate(found.parts):
            found.unsliced |= unsliced(part) << i
            for group in strict & part.bound.keys():
                found.named[group] = found.named.get(group, 0) | 1 << i
        return found

    def mask(self, group: int, option: int) -> int:
        return sum(1 << i for i, part in enumerate(self.parts) if option in part.bound.get(group, (option,)))

    def open(self, kit: int) -> bool:
        if kit & self.unsliced:
            return False
        return not self.named or all(kit & named for named in self.named.values())

    def parts_of(self, kit: int) -> list[PartView]:
        return [part for i, part in enumerate(self.parts) if kit >> i & 1]

    def may_be_empty(self, groups: Iterable[_Group], pool: Pool) -> bool:
        kits = {self.all}
        for group in groups:
            masks = {self.mask(group.id, option) for option in pool(group)}
            kits = {kit & mask for kit in kits for mask in masks}
            if 0 in kits or len(kits) > _MOST_CELLS:
                return True
        return False
