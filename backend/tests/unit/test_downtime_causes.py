"""Which printer a downtime cause is offered for — ``services.downtime_causes``, the one rule."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services.downtime_causes import fits, fits_all, models_of, stored_models


def _cause(models: str | None = '["*"]', swap: bool = False):
    return SimpleNamespace(printer_models=models, swap_mode_only=swap)


def _printer(model: str | None = "P1S", swap: bool = False):
    return SimpleNamespace(model=model, swap_mode_enabled=swap)


@pytest.mark.parametrize("stored", [None, "", "[]", "not json", '{"P1S": 1}'])
def test_an_unreadable_list_is_every_model(stored):
    assert models_of(_cause(stored)) == ["*"]


def test_a_stored_list_keeps_its_order_and_drops_repeats():
    assert stored_models(["P1S", "X1C", "P1S", " "]) == '["P1S", "X1C"]'
    assert stored_models(["P1S", "*"]) == '["*"]'
    assert stored_models([]) == '["*"]'


@pytest.mark.parametrize("model", ["P1S", "C12", "Bambu Lab P1S", "p1s"])
def test_a_model_is_matched_by_any_of_its_spellings(model):
    assert fits(_cause('["P1S"]'), _printer(model))


def test_another_model_or_none_does_not_fit():
    assert not fits(_cause('["P1S"]'), _printer("X1C"))
    assert not fits(_cause('["P1S"]'), _printer(None))
    assert fits(_cause('["*"]'), _printer(None))


def test_a_swap_mode_cause_fits_only_a_swap_mode_printer():
    assert fits(_cause(swap=True), _printer(swap=True))
    assert not fits(_cause(swap=True), _printer(swap=False))
    assert not fits(_cause('["X1C"]', swap=True), _printer("P1S", swap=True))


def test_a_gone_printer_takes_any_cause():
    assert fits(_cause('["P1S"]', swap=True), None)


def test_all_printers_must_fit():
    cause = _cause(swap=True)
    assert fits_all(cause, [_printer(swap=True), None])
    assert not fits_all(cause, [_printer(swap=True), _printer(swap=False)])
    assert fits_all(cause, [])
