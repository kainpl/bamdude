"""How long a test waits for something that does happen.

A bound on an event, a task or a gather that a test expects to complete only names a hang; 1-2 s raced a loaded CI
runner, and every integration run of 2026-11-29/30 had one such red test, a different one each time. ``EVENTUALLY``
is the bound for those. A bound that IS the claim — a latency, "answers at once", a "not within" — stays a literal
beside its reason. Guard: ``unit/test_eventual_waits_have_one_bound.py``.
"""

EVENTUALLY = 15
