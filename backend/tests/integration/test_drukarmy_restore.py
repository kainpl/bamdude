"""A restored copy does not talk to PrintArmy by itself (spec drukarmy-progress, §7).

The refresh token is good for one use: an old database that began to ask with it would close the
connection of the farm that lives on, and send its old numbers. So a full restore holds BamDude's own
asking until an administrator lets it go on. What a person presses works.

PrintArmy is the fake of ``test_drukarmy_calls``; the same tests run on PostgreSQL
(``test_drukarmy_restore_postgres.py``).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, update

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.drukarmy import DrukArmyTake
from backend.app.models.notification_template import NotificationTemplate
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.services import drukarmy_restore as restore, notification_service as service
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import Kept, kept  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, farm, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ROOT = Path(__file__).resolve().parents[3]


# --- the copy --------------------------------------------------------------------------------------


def _copy(tmp_path, tokens: list[str | None] | None) -> Path:
    """A prepared copy; without ``tokens`` – one from before the connection."""
    path = tmp_path / "bamdude.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, value TEXT NOT NULL)")
    conn.execute("INSERT INTO settings (key, value) VALUES ('language', 'uk')")
    column = "" if tokens is None else ", drukarmy_refresh_token TEXT"
    conn.execute(f"CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT{column})")
    conn.execute("INSERT INTO users (username) VALUES ('nobody')")
    for token in tokens or []:
        conn.execute("INSERT INTO users (drukarmy_refresh_token) VALUES (?)", (token,))
    conn.commit()
    conn.close()
    return path


def _settings(path: Path) -> dict[str, str]:
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute("SELECT key, value FROM settings").fetchall())
    finally:
        conn.close()


async def test_a_copy_with_a_connection_is_held(tmp_path):
    path = _copy(tmp_path, [None, "sealed"])
    assert restore.hold_in_prepared_copy(path)
    first = _settings(path)
    assert first.keys() == {"language", restore.HELD, restore.MARKER}
    assert restore.hold_in_prepared_copy(path)  # the copy of a farm that was held itself
    again = _settings(path)
    assert (again.keys(), again[restore.HELD]) == (first.keys(), first[restore.HELD])
    assert json.loads(again[restore.MARKER])["operation"] != json.loads(first[restore.MARKER])["operation"]


@pytest.mark.parametrize("tokens", [[], [None], None])
async def test_a_copy_without_one_is_as_it_was(tmp_path, tokens):
    path = _copy(tmp_path, tokens)
    assert not restore.hold_in_prepared_copy(path)
    assert _settings(path) == {"language": "uk"}


async def test_only_a_full_restore_holds():
    """The move from SQLite to PostgreSQL is the same farm."""
    app = ROOT / "backend" / "app"
    users = [
        path.relative_to(app).as_posix()
        for path in app.rglob("*.py")
        if "hold_in_prepared_copy" in path.read_text(encoding="utf-8")
    ]
    assert sorted(users) == ["api/routes/settings.py", "services/drukarmy_restore.py"]


async def test_the_restore_itself_holds(tmp_path):
    """A real backup of a connected farm through the real restore, in a process of its own."""
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "DEBUG": "false", "BAMDUDE_IGNORE_DOTENV": "1"}
    env.pop("MFA_ENCRYPTION_KEY", None)
    env.pop("DATABASE_URL", None)
    (tmp_path / "out").mkdir()
    process = subprocess.run(
        [sys.executable, "-m", "backend.tests.integration.drukarmy_restore_runner", str(tmp_path / "out")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    assert process.returncode == 0, process.stdout[-3000:] + process.stderr[-8000:]
    before, database = process.stdout.strip().splitlines()[-2:]
    assert before == "0"
    assert _settings(Path(database)).keys() >= {restore.HELD, restore.MARKER}


# --- while it is held -----------------------------------------------------------------------------


@pytest.fixture
async def held(kept) -> Kept:  # noqa: F811
    """A farm restored while both sides had changed since."""
    await kept.of()
    await kept.sets(25)
    kept.lands(20, printed=3)
    kept.db.add(Settings(key=restore.HELD, value="true"))
    await kept.db.commit()
    await kept.restarts()
    forget(kept)
    return kept


def forget(kept) -> None:  # noqa: F811
    kept.there.asked.clear()
    kept.there.requests.clear()


def silent(kept) -> bool:  # noqa: F811
    return not (kept.there.asked or kept.there.requests or kept.there.puts)


async def test_nothing_is_asked_by_itself(held):
    before = await held.row()
    for _ in range(4):
        await held.passes(15)
        await held.opens()  # the order's page
        account = held.farm.said(await held.farm.client.get(f"{API}/account"))  # the card in the settings
        assert (account["connected"], account["name"]) == (True, "Maker")
    assert silent(held)
    after = await held.row()
    assert (after.printed, after.read_at) == (before.printed, before.read_at)


async def test_an_account_whose_code_is_not_known_is_not_asked_for_it(held):
    await held.db.execute(update(User).values(drukarmy_code=None))
    await held.db.commit()
    held.there.clock.forward(3600)  # the access token is over: any question begins with the refresh one
    await held.opens()
    assert silent(held)


async def test_the_page_is_still_only_of_who_took_it(held):
    other, _ = await _make_user(held.farm.client, username="hers", permissions=["orders:read", "drukarmy:auth"])
    resp = await held.farm.client.post(f"{API}/orders/{held.project}/read", headers=other)
    assert resp.status_code == 403, resp.text


async def test_the_pages_say_so(held):
    async def said() -> tuple[bool, bool, int | None]:
        account = held.farm.said(await held.farm.client.get(f"{API}/account"))
        order = held.farm.said(await held.farm.client.get(f"{API}/orders/{held.project}"))
        assert order["take"]["ours"] == 25
        return account["sync_held"], order["sync_held"], order["take"]["sending"]

    assert await said() == (True, True, None)
    assert (await resumes(held)).status_code == 204
    assert await said() == (False, False, 25)


async def test_a_question_from_before_the_copy_can_be_answered(held):
    held.lands(30)
    await held.db.execute(update(DrukArmyTake).values(reserved=30))
    await held.db.commit()
    order = held.farm.said(await held.presses("here"))
    assert (order["sync_held"], order["take"]["ask"], order["take"]["reserved"]) == (True, None, 25)
    assert held.there.puts == [{"reserved": 25}]


async def test_what_a_person_presses_works(held):
    another = await held.farm.take(5, known=[held.number])
    assert (await held.farm.refuse(another["take_id"])).status_code == 204
    assert (held.there.posts, held.there.refusals) == (
        [{"request_id": 61719, "reserved_quantity": 5}],
        [another["take_id"]],
    )


# --- let go on --------------------------------------------------------------------------------------


async def resumes(kept, **sent):  # noqa: F811
    return await kept.farm.client.post(f"{API}/sync/resume", **sent)


async def test_the_first_round_follows(held):
    await held.passes(30)
    assert (await resumes(held)).status_code == 204
    await held.passes(1)
    assert held.there.asked
    assert (await held.row()).printed == 3
    await held.passes(2)
    assert held.there.puts == [{"reserved": 25}]
    held.there.puts.clear()
    forget(held)
    await held.opens()
    assert held.there.asked


async def test_who_may_let_it(held):
    client = held.farm.client
    some, _ = await _make_user(client, username="maker", permissions=["drukarmy:auth", "orders:update"])
    assert (await resumes(held, headers=some)).status_code == 403
    raw, hashed, prefix = generate_api_key()
    me = held.user
    held.db.add(
        APIKey(
            name="k",
            key_hash=hashed,
            key_prefix=prefix,
            user_id=me.id,
            owner_identity=me.account_identity,
            contract_version=1,
            can_access_cloud=True,
            can_read_status=True,
            can_control_printer=True,
            enabled=True,
        )
    )
    await held.db.commit()
    request = client.build_request("POST", f"{API}/sync/resume")
    request.headers.pop("Authorization", None)
    request.headers["X-API-Key"] = raw
    assert (await client.send(request)).status_code == 403
    await held.passes(10)
    assert silent(held)
    keeper, _ = await _make_user(client, username="keeper", permissions=["settings:update"])  # no maker at all
    assert (await resumes(held, headers=keeper)).status_code == 204


# --- the notice -------------------------------------------------------------------------------------


@pytest.fixture
async def restored(db_session, committing_client, monkeypatch):
    """The first start of a held copy: its marker, its people."""
    monkeypatch.setattr(service, "_internal_templates_ready", True)
    shipped = ROOT / "backend" / "app" / "data" / "notification_templates_uk.json"
    words = json.loads(shipped.read_text(encoding="utf-8"))[restore.EVENT]
    db_session.add(NotificationTemplate(event_type=restore.EVENT, is_default=True, **words))
    for name, role, events, active in (
        ("quiet", "admin", [], True),
        ("usual", "admin", None, True),
        ("left", "admin", None, False),
        ("maker", "user", None, True),
    ):
        db_session.add(User(username=name, password_hash="x", role=role, inbox_events=events, is_active=active))
    rows = {"language": "uk", restore.HELD: "true", restore.MARKER: '{"operation":"a"}'}
    db_session.add_all(Settings(key=key, value=value) for key, value in rows.items())
    await db_session.commit()
    service.notification_service.clear_template_cache()
    yield db_session
    service.notification_service.clear_template_cache()


async def told(db) -> list[tuple[str, str, dict]]:
    rows = await db.execute(
        select(User.username, UserNotification.message, UserNotification.extra_data)
        .join(User, User.id == UserNotification.user_id)
        .where(UserNotification.event_type == restore.EVENT)
        .order_by(User.username)
    )
    await db.commit()
    return list(rows.tuples().all())


async def test_every_administrator_is_told_once(restored):
    assert await restore.deliver_restore_notice(wait=1)
    assert not await restore.deliver_restore_notice(wait=1)
    notices = await told(restored)
    assert [name for name, _, _ in notices] == ["quiet", "test_admin", "usual"]
    assert all("Продовжити звірку" in message for _, message, _ in notices)
    assert {extra["url"] for _, _, extra in notices} == {"/settings?tab=network#card-drukarmy"}
    left = await restored.scalar(select(func.count()).select_from(Settings).where(Settings.key == restore.HELD))
    assert left == 1  # telling lets nothing go on


async def test_let_go_on_before_it_was_told(restored, committing_client):
    """The template came later than the administrator: there is nothing to tell any more."""
    await restored.execute(delete(NotificationTemplate).where(NotificationTemplate.event_type == restore.EVENT))
    await restored.commit()
    assert not await restore.deliver_restore_notice(wait=0)
    assert (await committing_client.post(f"{API}/sync/resume")).status_code == 204
    assert (await restored.scalars(select(Settings.key).where(Settings.key.contains("drukarmy_sync_held")))).all() == []
