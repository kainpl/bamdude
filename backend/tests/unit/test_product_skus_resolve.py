"""Which SKU a configuration carries, and which sets conflict (spec workshop-variant-skus,
rules 5–6). Pure: rows built by hand.

Groups: Tail {straight 1, angled 2} (group 10), Colour {black 3, white 4} (group 20).
"""

from __future__ import annotations

from types import SimpleNamespace

from backend.app.services.product_skus import SkuRow, base, chosen_in, conflicts, resolve

STRAIGHT, ANGLED, BLACK, WHITE = 1, 2, 3, 4
GROUP = {STRAIGHT: 10, ANGLED: 10, BLACK: 20, WHITE: 20}


def row(row_id: int, sku: str, *options: int) -> SkuRow:
    return SkuRow(id=row_id, sku=sku, options=frozenset(options), groups={o: GROUP[o] for o in options})


def test_no_rows_is_none():
    assert resolve([], {BLACK}) is None
    assert base([]) is None


def test_base_when_nothing_specific():
    rows = [row(1, "LMP")]
    assert resolve(rows, {BLACK, ANGLED}) == "LMP"
    assert resolve(rows, set()) == "LMP"
    assert base(rows) == "LMP"


def test_no_base_and_nothing_matching_is_none():
    assert resolve([row(2, "LMP-B", BLACK)], {WHITE}) is None
    assert base([row(2, "LMP-B", BLACK)]) is None


def test_most_specific_wins():
    rows = [row(1, "LMP"), row(2, "LMP-B", BLACK), row(3, "LMP-BA", BLACK, ANGLED)]
    assert resolve(rows, {BLACK, ANGLED}) == "LMP-BA"
    assert resolve(rows, {BLACK, STRAIGHT}) == "LMP-B"
    assert resolve(rows, {WHITE, ANGLED}) == "LMP"


def test_ambiguous_falls_back_to_base():
    rows = [row(1, "LMP"), row(2, "B", BLACK), row(3, "A", ANGLED)]
    assert resolve(rows, {BLACK, ANGLED}) == "LMP"
    assert resolve(rows, {BLACK, STRAIGHT}) == "B"


def test_ambiguous_without_base_is_none():
    assert resolve([row(2, "B", BLACK), row(3, "A", ANGLED)], {BLACK, ANGLED}) is None


def test_union_row_resolves_the_pair():
    rows = [row(1, "LMP"), row(2, "B", BLACK), row(3, "A", ANGLED), row(4, "BA", BLACK, ANGLED)]
    assert resolve(rows, {BLACK, ANGLED}) == "BA"


def test_conflicts_finds_the_pair():
    rows = [row(1, "LMP"), row(2, "B", BLACK), row(3, "A", ANGLED)]
    assert conflicts(rows) == [(2, 3)]


def test_incompatible_sets_are_no_conflict():
    assert conflicts([row(2, "B", BLACK), row(3, "W", WHITE)]) == []


def test_nested_sets_are_no_conflict():
    assert conflicts([row(1, "LMP"), row(2, "B", BLACK), row(3, "BA", BLACK, ANGLED)]) == []


def test_a_pair_with_its_union_row_is_no_conflict():
    assert conflicts([row(2, "B", BLACK), row(3, "A", ANGLED), row(4, "BA", BLACK, ANGLED)]) == []


def test_chosen_in_reads_the_merged_choices():
    configuration = SimpleNamespace(choices=[SimpleNamespace(option_id=BLACK), SimpleNamespace(option_id=STRAIGHT)])
    assert chosen_in(configuration) == {BLACK, STRAIGHT}
    assert chosen_in(None) == set()
