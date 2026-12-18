"""Worker group spec §5: a member blocked by an unproven stop and a broker that needs recovery are told to every
active administrator in the inbox, once per state per process run; nothing else is sent."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import worker_group_notices as notices

pytestmark = pytest.mark.asyncio

BLOCKED = "worker_services_blocked"
RECOVERY = "worker_broker_recovery_required"


@pytest.fixture
async def admins(db_session, monkeypatch):
    """Two active admins (one subscribed to nothing), an inactive admin and an operator."""
    from backend.app.services import notification_service as ns

    async def render(db, event_type, variables):
        assert event_type in {BLOCKED, RECOVERY}
        return f"{event_type} title", f"{event_type} body {variables.get('service', '')}"

    monkeypatch.setattr(ns, "render_internal_event", render)
    for role, events, active in (
        ("admin", [], True),
        ("admin", None, True),
        ("admin", [], False),
        ("user", None, True),
    ):
        db_session.add(
            User(username=str(uuid.uuid4()), password_hash="x", role=role, inbox_events=events, is_active=active)
        )
    await db_session.commit()
    users = (await db_session.execute(select(User))).scalars().all()
    return SimpleNamespace(ids=sorted(u.id for u in users if u.is_active and u.is_admin))


def _factory(db_session):
    class _Session:
        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *exc):
            return False

    return _Session


async def _rows(db_session, event=BLOCKED):
    return (
        (await db_session.execute(select(UserNotification).where(UserNotification.event_type == event))).scalars().all()
    )


async def _deliver(db_session, event=BLOCKED, member="assembly", reason="broker_restart_blocked", run_id="run-1"):
    return await notices.deliver(event, member, reason, run_id=run_id, session_factory=_factory(db_session), wait=1)


async def test_blocked_member_reaches_every_active_admin_once(db_session, admins):
    assert admins.ids and len(admins.ids) == 2
    assert await _deliver(db_session)
    assert sorted(r.user_id for r in await _rows(db_session)) == admins.ids
    await _deliver(db_session)
    assert len(await _rows(db_session)) == len(admins.ids)


async def test_second_blocked_member_gets_its_own_notice(db_session, admins):
    assert await _deliver(db_session, member="assembly")
    assert await _deliver(db_session, member="library_file")
    assert len(await _rows(db_session)) == 2 * len(admins.ids)


async def test_new_run_id_notifies_again(db_session, admins):
    assert await _deliver(db_session, run_id="run-1")
    assert await _deliver(db_session, run_id="run-2")
    assert len(await _rows(db_session)) == 2 * len(admins.ids)


async def test_extra_data_carries_url_and_reason(db_session, admins):
    await _deliver(db_session)
    await _deliver(db_session, event=RECOVERY, member="broker", reason="recovery_required")
    blocked = (await _rows(db_session))[0]
    assert blocked.extra_data == {"url": "/system", "reason_code": "broker_restart_blocked", "blocked_by": "assembly"}
    assert "assembly" in blocked.message
    recovery = (await _rows(db_session, RECOVERY))[0]
    assert recovery.extra_data == {"url": "/system", "reason_code": "recovery_required"}


async def test_a_dedupe_key_fits_its_column(db_session, admins):
    longest = max(("worker_broker_recovery_required", "broker"), ("worker_services_blocked", "library_preview_jobs"))
    await _deliver(db_session, event=longest[0], member=longest[1], run_id=uuid.uuid4().hex)
    keys = [r.dedupe_key for r in await _rows(db_session, longest[0])]
    assert keys and all(len(key) <= UserNotification.__table__.c.dedupe_key.type.length for key in keys)


async def test_failed_delivery_answers_false_and_never_raises(db_session, admins, monkeypatch, caplog):
    from backend.app.services import notification_inbox

    async def fail(*args, **kwargs):
        raise RuntimeError("inbox unavailable")

    monkeypatch.setattr(notification_inbox, "stage_admin_event", fail)
    assert await _deliver(db_session) is False
    assert "Worker group notice" in caplog.text


async def test_a_template_never_ready_answers_false(db_session, monkeypatch):
    from backend.app.services import notification_service as ns

    async def not_ready(db, event_type, variables):
        raise ns.InternalTemplateNotReady(event_type)

    monkeypatch.setattr(ns, "render_internal_event", not_ready)
    assert (
        await notices.deliver(
            BLOCKED, "assembly", "broker_restart_blocked", run_id="r", session_factory=_factory(db_session), wait=0
        )
        is False
    )


async def test_the_notices_have_shipped_templates_in_both_languages():
    import json
    from pathlib import Path

    from backend.app.services.notification_events import EVENT_CATALOG, IN_APP_ONLY_EVENTS

    data = Path(notices.__file__).resolve().parents[1] / "data"
    for lang in ("en", "uk"):
        templates = json.loads((data / f"notification_templates_{lang}.json").read_text(encoding="utf-8"))
        for event in (BLOCKED, RECOVERY):
            assert templates[event]["title_template"] and templates[event]["body_template"]
        assert "{service}" in templates[BLOCKED]["body_template"]
    assert {BLOCKED, RECOVERY} <= IN_APP_ONLY_EVENTS <= set(EVENT_CATALOG)
