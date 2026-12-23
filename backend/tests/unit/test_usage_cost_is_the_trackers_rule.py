"""One rule prices filament: what the usage tracker books a row with is what ``usage_reprice`` re-prices it with.

``filament_cost.usage_cost`` is that rule (owner's Р4; since upstream #4011 the tracker calls it instead
of keeping its own form at every site).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from backend.app.services.filament_cost import usage_cost

SERVICES = Path(__file__).resolve().parents[2] / "app" / "services"


@pytest.mark.parametrize(
    ("grams", "spool_price", "default_rate", "cost"),
    [
        (100.0, 20.0, 25.0, 2.0),  # the spool's own price wins
        (100.0, 200.0, 25.0, 20.0),
        (87.3, 31.99, 0.0, 2.79),
        (100.0, None, 25.0, 2.5),  # no price on the spool: the farm's rate
        (100.0, None, 0.0, None),  # no price anywhere: no cost, never 0.00
        (100.0, 0.0, 25.0, 0.0),  # a spool priced 0 is free, not "use the default" (upstream #4011)
        (100.0, 0.0, 0.0, 0.0),
        (0.1, 18.0, 25.0, 0.0),  # a cost that rounds to 0.00 is a cost
        (1250.5, 26.0, 25.0, 32.51),
        (None, 20.0, 25.0, None),
        (0.0, 20.0, 25.0, None),
        (0.0, 0.0, 25.0, None),
    ],
)
def test_what_a_usage_row_costs(grams, spool_price, default_rate, cost):
    assert usage_cost(grams, spool_price, default_rate) == cost


def test_nobody_prices_a_built_in_spool_by_hand():
    """``cost_per_kg`` is turned into money in ``filament_cost`` only: the tracker and the re-pricing pass it on."""
    calls = 0
    for name in ("usage_tracker.py", "usage_reprice.py"):
        tree = ast.parse((SERVICES / name).read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "usage_cost":
                calls += 1
            if name == "usage_tracker.py" and isinstance(node, ast.Attribute) and node.attr == "cost_per_kg":
                call = parents[node]
                assert isinstance(call, ast.Call) and getattr(call.func, "id", None) == "usage_cost", node.lineno
    assert calls >= 6, "no booking site found: has the tracker moved?"
