"""{submitted_by} / {submitted_by_email} in print notifications (upstream #3584).

The person who sent the job reaches the print start / complete / failed / stopped
templates, so a message can name them and a webhook bridge can turn the email
into a chat mention. The email only while an administrator has turned it on.
"""

from unittest.mock import AsyncMock, patch

import pytest

from backend.app.core.auth import get_password_hash
from backend.app.models.user import User
from backend.app.services.notification_service import notification_service

pytestmark = pytest.mark.integration


async def _email_setting(db, enabled):
    from backend.app.models.settings import Settings

    db.add(Settings(key="notification_submitter_email_enabled", value="true" if enabled else "false"))
    await db.commit()


async def _user(db, username, email):
    user = User(username=username, email=email, password_hash=get_password_hash("Whatever1!"), is_active=True)
    db.add(user)
    await db.commit()
    return user.id


async def _variables(event, db, created_by_id, status="completed"):
    send = AsyncMock()
    archive_data = {"created_by_id": created_by_id}
    with patch.object(notification_service, "_send_to_providers", send):
        if event == "print_start":
            await notification_service.on_print_start(1, "X1C", {"filename": "part.3mf"}, db, archive_data=archive_data)
        else:
            await notification_service.on_print_complete(
                1, "X1C", status, {"filename": "part.3mf"}, db, archive_data=archive_data
            )
    send.assert_awaited_once()
    variables = send.await_args.kwargs["variables"]
    return {k: v for k, v in variables.items() if k.startswith("submitted_by")}


@pytest.fixture(autouse=True)
async def provider(notification_provider_factory):
    return await notification_provider_factory(
        name="Bridge", on_print_start=True, on_print_complete=True, on_print_failed=True, on_print_stopped=True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "status"),
    [("print_start", None), ("print_complete", "completed"), ("print_failed", "failed"), ("print_stopped", "stopped")],
)
async def test_the_submitter_and_their_email(event, status, db_session):
    await _email_setting(db_session, True)
    user_id = await _user(db_session, "alice", "alice@example.com")

    assert await _variables(event, db_session, user_id, status=status) == {
        "submitted_by": "alice",
        "submitted_by_email": "alice@example.com",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [None, False], ids=["unset", "off"])
async def test_the_email_stays_empty_unless_an_admin_turned_it_on(enabled, db_session):
    if enabled is not None:
        await _email_setting(db_session, enabled)
    user_id = await _user(db_session, "carol", "carol@example.com")

    assert await _variables("print_complete", db_session, user_id) == {
        "submitted_by": "carol",
        "submitted_by_email": "",
    }


@pytest.mark.asyncio
async def test_a_submitter_without_an_email(db_session):
    await _email_setting(db_session, True)
    user_id = await _user(db_session, "bob", None)

    assert await _variables("print_complete", db_session, user_id) == {"submitted_by": "bob", "submitted_by_email": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("created_by_id", [None, 9999], ids=["nobody", "user-gone"])
async def test_no_submitter_leaves_them_empty(created_by_id, db_session):
    """Empty, not missing: a Home Assistant Data object keeps a placeholder with no variable as written."""
    assert await _variables("print_complete", db_session, created_by_id) == {
        "submitted_by": "",
        "submitted_by_email": "",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "failed", "stopped"])
async def test_a_completion_without_an_archive_leaves_them_empty(status, db_session):
    """A print whose start was missed ends with no archive: empty, never the placeholder."""
    send = AsyncMock()
    with patch.object(notification_service, "_send_to_providers", send):
        await notification_service.on_print_complete(
            1, "X1C", status, {"filename": "part.3mf"}, db_session, archive_data=None
        )
    send.assert_awaited_once()
    variables = send.await_args.kwargs["variables"]
    assert {k: v for k, v in variables.items() if k.startswith("submitted_by")} == {
        "submitted_by": "",
        "submitted_by_email": "",
    }


@pytest.mark.asyncio
async def test_a_failed_lookup_never_stops_the_notification(db_session):
    user_id = await _user(db_session, "dave", "dave@example.com")
    real_execute = db_session.execute

    async def failing_user_read(statement, *args, **kwargs):
        if "users" in str(statement) and "username" in str(statement):
            raise RuntimeError("database gone")
        return await real_execute(statement, *args, **kwargs)

    with patch.object(db_session, "execute", failing_user_read):
        assert await _variables("print_complete", db_session, user_id) == {
            "submitted_by": "",
            "submitted_by_email": "",
        }


@pytest.mark.parametrize("event", ["print_start", "print_complete", "print_failed", "print_stopped"])
def test_the_template_editor_lists_both(event):
    from backend.app.schemas.notification_template import EVENT_VARIABLES, SAMPLE_DATA

    for name in ("submitted_by", "submitted_by_email"):
        assert name in EVENT_VARIABLES[event]
        assert SAMPLE_DATA[event][name]


def test_a_git_restore_never_grants_the_consent():
    """Consent is an administrator's act: a backup that says "on" does not turn it on."""
    from backend.app.services.git_restore import _RESTORABLE_SETTING_KEYS

    assert "notification_submitter_email_enabled" not in _RESTORABLE_SETTING_KEYS


@pytest.mark.asyncio
async def test_a_git_restore_reports_the_consent_as_an_administrators_setting(db_session):
    """Skipped as an authentication setting to set in its editor, not as an unknown key."""
    from backend.app.services.git_restore import GitRestoreService, _CategoryTally

    tally = _CategoryTally()
    await GitRestoreService()._restore_settings(
        db_session, {"settings": {"notification_submitter_email_enabled": "true"}}, True, tally
    )

    assert {note["code"] for note in tally.notes} == {"settingsAuthSkipped"}
    assert tally.restored == 0
