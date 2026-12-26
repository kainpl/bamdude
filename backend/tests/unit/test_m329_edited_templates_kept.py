"""m329: a template edited since the last start survives the update that would have overwritten it (#164)."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from backend.app.migrations import m329_edited_templates_kept as m329
from backend.app.models.notification_template import NotificationTemplate
from backend.app.services import locale_updater

pytestmark = pytest.mark.asyncio

_STARTED = datetime(2026, 12, 20, 8, 0, 0)


def _factory(db_session):
    class _Session:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *exc):
            return False

    return _Session


async def _farm(db_session, lang="uk"):
    """A farm as its last start left it: every shipped template rewritten in the same moment."""
    await locale_updater._update_notification_templates(db_session, lang)
    await db_session.execute(
        update(NotificationTemplate).values(created_at=_STARTED - timedelta(days=90), updated_at=_STARTED)
    )
    await db_session.commit()


async def _touch(db_session, event_type, **values):
    await db_session.execute(
        update(NotificationTemplate).where(NotificationTemplate.event_type == event_type).values(**values)
    )
    await db_session.commit()


async def _customised(db_session):
    rows = await db_session.execute(
        select(NotificationTemplate.event_type).where(NotificationTemplate.is_default.is_(False))
    )
    return {event_type for (event_type,) in rows.all()}


async def test_an_edit_made_since_the_last_start_becomes_the_persons_own(db_session):
    await _farm(db_session)
    await _touch(db_session, "print_start", body_template="моє", updated_at=_STARTED + timedelta(hours=3))

    await m329.seed(_factory(db_session))
    await m329.seed(_factory(db_session))  # DEBUG runs the latest migration on every start
    await locale_updater._update_notification_templates(db_session, "uk")
    await db_session.commit()

    assert await _customised(db_session) == {"print_start"}
    body = await db_session.scalar(
        select(NotificationTemplate.body_template).where(NotificationTemplate.event_type == "print_start")
    )
    assert body == "моє"


async def test_an_older_shipped_text_is_not_taken_for_an_edit(db_session):
    # What an earlier version shipped differs from today's text too, but nobody touched it since the start.
    await _farm(db_session)
    await _touch(db_session, "print_start", body_template="an older default", updated_at=_STARTED)

    await m329.seed(_factory(db_session))

    assert await _customised(db_session) == set()


async def test_a_template_reset_since_the_last_start_stays_shipped(db_session):
    await _farm(db_session)
    english = locale_updater.shipped_template("print_start", "en")
    await _touch(
        db_session,
        "print_start",
        title_template=english["title_template"],
        body_template=english["body_template"],
        updated_at=_STARTED + timedelta(hours=3),
    )

    await m329.seed(_factory(db_session))

    assert await _customised(db_session) == set()


async def test_a_template_another_migration_of_this_update_added_stays_shipped(db_session):
    await _farm(db_session)
    now = _STARTED + timedelta(days=5)
    await _touch(db_session, "plate_changer_empty", body_template="as seeded", created_at=now, updated_at=now)

    await m329.seed(_factory(db_session))

    assert await _customised(db_session) == set()


async def test_an_empty_database_is_left_alone(db_session):
    await m329.seed(_factory(db_session))
    assert await _customised(db_session) == set()
