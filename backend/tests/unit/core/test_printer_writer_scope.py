"""A later-run request's printers are its captured authority's scope (G01·П1 §4.4, N62).

A slice runs after its request returned, on the authority the door captured. The
printers it reads (whose nozzles and spools plan the slice) are that authority's scope,
read when the plan runs: a key — its list ∩ its owner's; a session or a long-lived
token — its person's; an authority no longer valid — none; the authentication store
failing — the job's error, never "no printer"; no authority at all (a trusted server
writer) — every printer.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.core import printer_scope
from backend.app.services import domain_authority

OWNER = SimpleNamespace(id=7, is_active=True, is_admin=False)


@pytest.fixture
def reach(monkeypatch):
    """The owner's scope, read at the time of each call."""
    current = {"scope": frozenset({2, 3})}

    async def fake_user_scope(db, user):
        if not user.is_active:
            return frozenset()
        return current["scope"]

    monkeypatch.setattr(printer_scope, "user_scope", fake_user_scope)
    return current


def principal(**kwargs):
    return SimpleNamespace(user=OWNER, capture=object(), api_key=None, long_lived_token=None, **kwargs)


def answer(monkeypatch, value):
    async def fake_fresh(db, authority, **kwargs):
        if isinstance(value, BaseException):
            raise value
        return value

    monkeypatch.setattr(domain_authority, "fresh", fake_fresh)


async def test_a_key_is_its_list_and_its_owner(monkeypatch, reach):
    key = SimpleNamespace(printer_ids=[1, 2])
    answer(monkeypatch, SimpleNamespace(user=OWNER, capture=object(), api_key=key, long_lived_token=None))
    assert await printer_scope.writer_scope(None, object()) == frozenset({2})


async def test_a_session_and_a_long_lived_token_are_their_person(monkeypatch, reach):
    answer(monkeypatch, principal())
    assert await printer_scope.writer_scope(None, object()) == frozenset({2, 3})
    answer(monkeypatch, SimpleNamespace(user=OWNER, capture=object(), api_key=None, long_lived_token=object()))
    assert await printer_scope.writer_scope(None, object()) == frozenset({2, 3})


async def test_the_scope_is_read_when_the_plan_runs(monkeypatch, reach):
    answer(monkeypatch, principal())
    assert await printer_scope.writer_scope(None, object()) == frozenset({2, 3})
    reach["scope"] = frozenset({3})  # removed from a group after the capture
    assert await printer_scope.writer_scope(None, object()) == frozenset({3})


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_an_authority_no_longer_valid_reads_no_printer(monkeypatch, reach, status):
    answer(monkeypatch, HTTPException(status, "Authority changed"))
    assert await printer_scope.writer_scope(None, object()) == frozenset()


async def test_a_deactivated_person_reads_no_printer(monkeypatch, reach):
    answer(monkeypatch, SimpleNamespace(user=SimpleNamespace(id=7, is_active=False, is_admin=False), api_key=None))
    assert await printer_scope.writer_scope(None, object()) == frozenset()


async def test_the_authentication_store_failing_is_the_jobs_error(monkeypatch, reach):
    answer(monkeypatch, HTTPException(503, "Authentication database unavailable"))
    with pytest.raises(HTTPException) as raised:
        await printer_scope.writer_scope(None, object())
    assert raised.value.status_code == 503

    from backend.app.core.auth import AUTH_DATABASE_FAILURES

    assert TimeoutError in AUTH_DATABASE_FAILURES
    answer(monkeypatch, TimeoutError("auth store timed out"))
    with pytest.raises(TimeoutError):
        await printer_scope.writer_scope(None, object())


async def test_no_authority_is_every_printer(monkeypatch, reach):
    answer(monkeypatch, None)
    assert await printer_scope.writer_scope(None, None) is None


async def test_an_authority_fresh_names_no_person_for_reads_no_printer(monkeypatch, reach):
    """A chat writer with no linked person: no slice door captures one; fail closed."""
    answer(monkeypatch, None)
    assert await printer_scope.writer_scope(None, object()) == frozenset()
