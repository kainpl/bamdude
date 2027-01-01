"""Unit tests for ``delete_user`` orphan-auth cleanup.

Pinned behaviour (upstream Bambuddy #1285 / commit 4d8dbc83): deleting a
user must also delete every row in ``user_oidc_links``, ``user_totp``,
``user_otp_codes`` and ``long_lived_tokens`` referencing them. The
existing ``api_keys`` cleanup (#1182 pattern) is already covered.

These tests instantiate the route function directly with mocked DB calls
so they don't depend on the full integration harness — the assertion is
structural (each DELETE statement is issued), not behavioural.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from itertools import chain, repeat
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.sql.dml import Delete

# ⚠️ Imported for its side effect, not its name: ``Printer`` declares a
# relationship to ``PrinterLocation`` by string, and SQLAlchemy cannot resolve
# it unless that module has been imported. ``delete_user`` touches the printer
# mapper through the queue, so without this the file passes only when some
# other test in the run happens to have imported it first.
import backend.app.models.printer_location  # noqa: F401
from backend.app.models.api_key import APIKey
from backend.app.models.long_lived_token import LongLivedToken
from backend.app.models.oidc_provider import UserOIDCLink
from backend.app.models.user_otp_code import UserOTPCode
from backend.app.models.user_totp import UserTOTP


def _collect_deleted_models(db_mock: AsyncMock) -> list[type]:
    """Return the list of ORM models passed into ``db.execute(delete(...))`` calls.

    Walks the ``call_args_list`` and pulls the ``entity_description`` out of
    each statement. Returns models in execution order.
    """
    models: list[type] = []
    for call in db_mock.execute.call_args_list:
        if not call.args:
            continue
        stmt = call.args[0]
        if not isinstance(stmt, Delete):
            continue
        try:
            desc = stmt.entity_description
        except AttributeError:
            continue
        if desc:
            models.append(desc.get("table", stmt.table).name)
    return models


@pytest.mark.asyncio
async def test_delete_user_clears_oidc_mfa_otp_token_rows(monkeypatch):
    """The four user-FK tables get an explicit DELETE issued by the route.

    Pinned because SQLite's ``foreign_keys=OFF`` means the model-level
    ``ON DELETE CASCADE`` never fires; without the explicit DELETEs, the
    rows persist as orphans and block SSO re-login (#1285).
    """
    # Build a mock user. Route reads `user_id` from the path parameter
    # but also fetches the user from the DB before deleting.
    user = MagicMock()
    user.id = 42
    user.username = "to-delete"
    user.is_active = True
    user.is_administrator = False
    user.groups = []
    user.account_identity = "22222222-2222-4222-8222-222222222222"
    user.session_generation = 0

    db = AsyncMock()
    db.scalar = AsyncMock(return_value=user)
    # First db.execute → the SELECT for the user
    select_result = MagicMock()
    select_result.scalar_one_or_none = MagicMock(return_value=user)
    # The PrintQueueItem ID SELECT yields no rows for this test
    select_pq_result = MagicMock()
    select_pq_result.scalars = MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    # Subsequent updates / deletes don't need a meaningful return; there is one for every column that
    # names a person, so their number grows with the schema.
    db.execute = AsyncMock(side_effect=chain([select_result, select_pq_result], repeat(MagicMock())))
    db.delete = AsyncMock()
    db.commit = AsyncMock()
    db.scalars = AsyncMock(return_value=[])

    from backend.app.api.routes.users import delete_user

    # Route's auth dependency is bypassed by passing a sentinel; same
    # pattern as how the route does in production. We pass a fake admin
    # token via ``_`` (the route uses RequirePermission which would
    # validate in the integration harness, not here at the call layer).
    admin = MagicMock()
    admin.id = 1
    admin.username = "admin"
    from backend.app.core.auth_lifetime import FrozenAuthority

    admin._auth_capture = FrozenAuthority("session", "11111111-1111-4111-8111-111111111111", 1, 0, "synthetic-sid")
    admin.is_admin = True
    # This structural test only records orphan DELETE statements. Real guard,
    # generation and concurrent revocation behavior has separate SQL tests.
    monkeypatch.setattr("backend.app.api.routes.users.guard_accounts", AsyncMock(return_value=object()))
    monkeypatch.setattr("backend.app.api.routes.users.validate_captured", AsyncMock(return_value=MagicMock(user=admin)))
    monkeypatch.setattr("backend.app.api.routes.users.stage_end_sessions", AsyncMock())
    # The user-policy walk reads every table from the metadata: register them all, as the app does.
    from backend.app.core.database import import_all_models

    import_all_models()

    # N52 C03: the departing author's queue lanes and held rows have their own SQL tests
    # (test_filament_scope_n52.py); here nobody is limited and no lane is taken.
    @asynccontextmanager
    async def no_lanes(_db, _queue_ids):
        yield

    monkeypatch.setattr("backend.app.services.queue_ops.claim_lanes", no_lanes)
    monkeypatch.setattr("backend.app.core.printer_scope.departing_author_rows", AsyncMock(return_value={}))
    monkeypatch.setattr("backend.app.core.printer_scope.hold_departing_author", AsyncMock())

    await delete_user(user_id=42, delete_items=False, _admin=admin, current_user=admin, db=db)

    issued_deletes = _collect_deleted_models(db)
    # APIKey (existing) + UserOIDCLink + UserTOTP + UserOTPCode +
    # LongLivedToken (new) must ALL be issued.
    assert APIKey.__tablename__ in issued_deletes, "APIKey cleanup must remain (regression guard)"
    assert UserOIDCLink.__tablename__ in issued_deletes, "OIDC link cleanup missing (#1285)"
    assert UserTOTP.__tablename__ in issued_deletes, "TOTP cleanup missing (#1285)"
    assert UserOTPCode.__tablename__ in issued_deletes, "OTP-code cleanup missing (#1285)"
    assert LongLivedToken.__tablename__ in issued_deletes, "long-lived token cleanup missing (#1285)"
    # Finally the user itself is deleted via db.delete(user)
    assert "users" in issued_deletes
    db.commit.assert_awaited()
