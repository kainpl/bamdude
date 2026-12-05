"""A bug report's private contacts and its support pack, uploaded to the relay after the report.

The relay is an ``httpx.MockTransport``; the pack builder is a stand-in that writes a
small ZIP where the real one would, so the uploader's own cleanup is what is tested.
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.bug_report import BugReport
from backend.app.services import bug_report as service, bug_report_pack, support_pack
from backend.app.services.bug_report_pack import pack_uploader
from backend.app.services.log_window import LogWindow

pytestmark = pytest.mark.integration

RELAY = "https://relay.example.org/api/bug-report"
PACK_URL = "https://relay.example.org/api/bug-report/pack/41"


def _utc(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat().replace("+00:00", "Z")


class Relay:
    """The relay's three doors: the report, the status proxy and the pack upload."""

    def __init__(self):
        self.report_body: dict = {
            "success": True,
            "issue_number": 7,
            "issue_url": "https://github.com/x/7",
        }
        self.pack_offer = {"pack_upload_url": PACK_URL, "pack_token": "tok-1", "pack_token_expires_at": _utc(hours=24)}
        self.put_answers: list = [httpx.Response(200, json={"sha256": "ab", "bytes": 1})]
        self.payloads: list[dict] = []
        self.puts: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == RELAY:
            payload = json.loads(request.content)
            self.payloads.append(payload)
            body = dict(self.report_body)
            if payload.get("pack_requested"):
                body.update(self.pack_offer)
            return httpx.Response(200, json=body)
        if request.method == "POST" and str(request.url) == f"{RELAY}/status":
            return httpx.Response(200, json={"success": True, "statuses": []})
        if request.method == "PUT":
            request.read()
            self.puts.append(request)
            answer = self.put_answers.pop(0) if len(self.put_answers) > 1 else self.put_answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return httpx.Response(404)


class _HttpxWith:
    """``httpx`` as a module sees it, with every client talking to the fake relay."""

    def __init__(self, relay: Relay):
        self._transport = httpx.MockTransport(relay.handler)

    def AsyncClient(self, *args, **kwargs):  # noqa: N802 — stands in for the class
        kwargs.pop("transport", None)
        return httpx.AsyncClient(*args, transport=self._transport, **kwargs)

    def __getattr__(self, name):
        return getattr(httpx, name)


@pytest.fixture
async def relay(monkeypatch, test_engine):
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(service, "async_session", factory)
    monkeypatch.setattr("backend.app.core.database.async_session", factory)
    monkeypatch.setattr(service, "BUG_REPORT_RELAY_URL", RELAY)
    service._rate_limit_timestamps.clear()
    fake = Relay()
    monkeypatch.setattr(service, "httpx", _HttpxWith(fake))
    monkeypatch.setattr(bug_report_pack, "httpx", _HttpxWith(fake))

    async def build(**kwargs):
        fake.build_kwargs = kwargs
        directory = support_pack.packs_dir() / uuid.uuid4().hex
        directory.mkdir(parents=True)
        (directory / support_pack.PACK_MARKER).write_text("")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("support-info.json", "{}")
        path = directory / support_pack.PACK_NAME
        path.write_bytes(buffer.getvalue())
        return support_pack.SupportPack(
            path, directory, path.stat().st_size, "00", LogWindow(None, None, False, None, 0)
        )

    monkeypatch.setattr(bug_report_pack, "build_support_pack", build)
    fake.rows = lambda: _rows(factory)
    yield fake
    await pack_uploader.stop()


async def _rows(factory) -> list[BugReport]:
    async with factory() as db:
        return list((await db.execute(select(BugReport).order_by(BugReport.id))).scalars().all())


async def _submit(async_client, **body):
    body.setdefault("description", "It broke")
    body.setdefault("include_support_info", False)
    response = await async_client.post("/api/v1/bug-report/submit", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _packs_left() -> list[str]:
    root = support_pack.packs_dir()
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


async def test_payload_carries_contacts_never_reporter_email(relay):
    await service.submit_report(
        description="It broke",
        contacts=[{"channel": "telegram", "value": "@someone"}],
        environment_survey=None,
        pack_requested=False,
        screenshot_base64=None,
        support_info=None,
    )

    payload = relay.payloads[-1]
    assert payload["contacts"] == [{"channel": "telegram", "value": "@someone"}]
    assert "reporter_email" not in payload
    assert "pack_requested" not in payload


async def test_email_field_becomes_email_contact(async_client, relay):
    await _submit(async_client, email="me@example.org")

    payload = relay.payloads[-1]
    assert payload["contacts"] == [{"channel": "email", "value": "me@example.org"}]
    assert "reporter_email" not in payload


async def test_contacts_are_bounded_and_email_checked(async_client, relay):
    too_many = [{"channel": "other", "value": str(n)} for n in range(4)]
    response = await async_client.post("/api/v1/bug-report/submit", json={"description": "x", "contacts": too_many})
    assert response.status_code == 422
    bad_email = [{"channel": "email", "value": "not an address"}]
    response = await async_client.post("/api/v1/bug-report/submit", json={"description": "x", "contacts": bad_email})
    assert response.status_code == 422
    assert relay.payloads == []


async def test_survey_saved_on_submit(async_client, relay, db_session):
    survey = {"install_method": "compose", "host": "nas", "notes": "Synology"}
    await _submit(async_client, environment_survey=survey)

    assert relay.payloads[-1]["environment_survey"] == survey
    body = (await async_client.get("/api/v1/bug-report/environment")).json()
    assert body["survey"]["host"] == "nas" and body["survey"]["notes"] == "Synology"


async def test_an_empty_survey_clears_the_saved_one(async_client, relay):
    await _submit(async_client, environment_survey={"install_method": "compose"})
    await _submit(async_client, environment_survey={})

    assert "environment_survey" not in relay.payloads[-1]
    body = (await async_client.get("/api/v1/bug-report/environment")).json()
    assert body["survey"] is None


async def test_pack_uploaded_after_report(async_client, relay):
    result = await _submit(async_client, include_pack=True)
    assert result["pack_status"] == "pending"
    await pack_uploader.join()

    assert relay.payloads[-1]["pack_requested"] is True
    put = relay.puts[-1]
    assert str(put.url) == PACK_URL
    assert put.headers["authorization"] == "Bearer tok-1"
    assert put.headers["content-type"] == "application/zip"
    assert int(put.headers["content-length"]) == len(put.content)
    assert put.content[:4] == b"PK\x03\x04"
    assert relay.build_kwargs["purpose"] == "upload"

    row = (await relay.rows())[-1]
    assert row.pack_status == "uploaded"
    assert row.pack_bytes == len(put.content)
    assert row.pack_token is None and row.pack_upload_url is None
    assert _packs_left() == []


async def test_old_relay_marks_pack_unsupported(async_client, relay):
    relay.pack_offer = {}
    result = await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    assert result["pack_status"] == "unsupported"
    assert relay.puts == []
    assert (await relay.rows())[-1].pack_status == "unsupported"


async def test_a_plain_http_pack_url_on_another_origin_is_not_used(async_client, relay):
    relay.pack_offer = {**relay.pack_offer, "pack_upload_url": "http://elsewhere.example.net/pack/41"}
    result = await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    assert result["pack_status"] == "unsupported"
    assert relay.puts == []
    row = (await relay.rows())[-1]
    assert row.pack_token is None and row.pack_upload_url is None


async def test_413_marks_too_large_without_retry(async_client, relay):
    relay.put_answers = [httpx.Response(413, json={"error": "pack_too_large"})]
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    row = (await relay.rows())[-1]
    assert (row.pack_status, row.pack_error) == ("failed", "too_large")
    listed = (await async_client.get("/api/v1/bug-report/reports")).json()["reports"][0]
    assert listed["pack_retry_available"] is False
    retry = await async_client.post(f"/api/v1/bug-report/reports/{row.id}/pack/retry")
    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "pack_retry_unavailable"
    assert _packs_left() == []


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(401, json={"error": "token_invalid_or_expired"}), "token_expired"),
        (httpx.Response(415, json={"error": "not_a_zip"}), "not_a_zip"),
        (httpx.Response(429, json={"error": "pack_rate_limited"}), "rate_limited"),
        (httpx.Response(507, json={"error": "pack_storage_full"}), "storage_full"),
        (httpx.Response(409, json={"error": "pack_upload_in_progress"}), "network"),
        (httpx.Response(400, json={"error": "pack_incomplete"}), "network"),
    ],
)
async def test_relay_refusals_map_to_errors(async_client, relay, answer, error):
    relay.put_answers = [answer]
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    row = (await relay.rows())[-1]
    assert (row.pack_status, row.pack_error) == ("failed", error)


async def test_already_received_counts_as_uploaded(async_client, relay):
    relay.put_answers = [httpx.Response(409, json={"error": "pack_already_received"})]
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    assert (await relay.rows())[-1].pack_status == "uploaded"


async def test_network_failure_then_retry_succeeds(async_client, relay):
    relay.put_answers = [httpx.ConnectError("down"), httpx.Response(200, json={"sha256": "ab", "bytes": 1})]
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    row = (await relay.rows())[-1]
    assert (row.pack_status, row.pack_error) == ("failed", "network")
    listed = (await async_client.get("/api/v1/bug-report/reports")).json()["reports"][0]
    assert listed["pack_retry_available"] is True

    retry = await async_client.post(f"/api/v1/bug-report/reports/{row.id}/pack/retry")
    assert retry.status_code == 200, retry.text
    await pack_uploader.join()

    row = (await relay.rows())[-1]
    assert (row.pack_status, row.pack_error) == ("uploaded", None)
    assert len(relay.puts) == 2
    assert _packs_left() == []


async def test_retry_refused_after_token_expiry(async_client, relay, db_session):
    report = BugReport(
        description="old",
        status="submitted",
        pack_status="failed",
        pack_error="network",
        pack_upload_url=PACK_URL,
        pack_token="tok-old",
        pack_token_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1),
    )
    db_session.add(report)
    await db_session.commit()

    retry = await async_client.post(f"/api/v1/bug-report/reports/{report.id}/pack/retry")

    assert retry.status_code == 409
    assert retry.json()["detail"]["error"] == "pack_retry_unavailable"
    assert relay.puts == []


async def test_expired_token_is_erased_on_list(async_client, relay, db_session):
    expired = BugReport(
        description="old",
        status="submitted",
        pack_status="failed",
        pack_error="network",
        pack_upload_url=PACK_URL,
        pack_token="tok-old",
        pack_token_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1),
    )
    live = BugReport(
        description="new",
        status="submitted",
        pack_status="failed",
        pack_error="network",
        pack_upload_url=PACK_URL,
        pack_token="tok-live",
        pack_token_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
    )
    db_session.add_all([expired, live])
    await db_session.commit()

    listed = (await async_client.get("/api/v1/bug-report/reports")).json()["reports"]

    by_id = {r["id"]: r for r in listed}
    assert by_id[expired.id]["pack_retry_available"] is False
    assert by_id[live.id]["pack_retry_available"] is True
    rows = {r.id: r for r in await relay.rows()}
    assert rows[expired.id].pack_token is None and rows[expired.id].pack_upload_url is None
    assert rows[live.id].pack_token == "tok-live"


def _refuse_uploaded_writes(monkeypatch, refusals: int | None):
    """The database refuses the first ``refusals`` writes of an upload's outcome (None: every one)."""
    from sqlalchemy.exc import OperationalError

    original = pack_uploader._set
    state = {"left": refusals}

    async def flaky(report_id, **values):
        if values.get("pack_status") == "uploaded" and (state["left"] is None or state["left"] > 0):
            if state["left"] is not None:
                state["left"] -= 1
            raise OperationalError("UPDATE bug_reports", {}, Exception("database is locked"))
        await original(report_id, **values)

    monkeypatch.setattr(pack_uploader, "_set", flaky)
    monkeypatch.setattr(bug_report_pack, "_FINISH_DELAYS", (0.0, 0.0, 0.0))
    return state


async def test_a_refused_outcome_write_is_tried_again(async_client, relay, monkeypatch):
    _refuse_uploaded_writes(monkeypatch, refusals=2)
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    row = (await relay.rows())[-1]
    assert (row.pack_status, row.pack_error) == ("uploaded", None)


async def test_an_outcome_the_database_kept_refusing_is_written_by_the_sweep(async_client, relay, monkeypatch):
    state = _refuse_uploaded_writes(monkeypatch, refusals=None)
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()
    assert (await relay.rows())[-1].pack_status == "uploading"

    state["left"] = 0
    await pack_uploader.sweep()

    row = (await relay.rows())[-1]
    assert (row.pack_status, row.pack_token) == ("uploaded", None)


async def test_the_sweep_erases_expired_keys_without_the_list(relay, db_session, monkeypatch):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expired = BugReport(
        description="old",
        status="submitted",
        pack_status="failed",
        pack_error="network",
        pack_upload_url=PACK_URL,
        pack_token="tok-old",
        pack_token_expires_at=now - timedelta(minutes=1),
    )
    live = BugReport(
        description="new",
        status="submitted",
        pack_status="failed",
        pack_error="network",
        pack_upload_url=PACK_URL,
        pack_token="tok-live",
        pack_token_expires_at=now + timedelta(hours=1),
    )
    db_session.add_all([expired, live])
    await db_session.commit()

    swept = asyncio.Event()
    real_sweep = pack_uploader.sweep

    async def sweep_and_tell():
        await real_sweep()
        swept.set()

    monkeypatch.setattr(pack_uploader, "sweep", sweep_and_tell)
    # Nobody opens the list: the loop alone runs the sweep.
    pack_uploader.start_sweeps(interval=0.01)
    await asyncio.wait_for(swept.wait(), timeout=10)
    await pack_uploader.stop()

    rows = {r.id: r for r in await relay.rows()}
    assert rows[expired.id].pack_token is None and rows[expired.id].pack_upload_url is None
    assert rows[live.id].pack_token == "tok-live"


async def test_startup_marks_interrupted_and_sweeps_dirs(relay, db_session):
    db_session.add_all(
        [
            BugReport(description="a", status="submitted", pack_status="pending"),
            BugReport(description="b", status="submitted", pack_status="uploading"),
            BugReport(description="c", status="submitted", pack_status="uploaded"),
        ]
    )
    await db_session.commit()
    stale = support_pack.packs_dir() / "left-by-a-crash"
    stale.mkdir(parents=True)
    (stale / support_pack.PACK_MARKER).write_text("")

    async with service.async_session() as db:
        assert await pack_uploader.mark_interrupted(db) == 2
    assert support_pack.sweep_stale() == 1

    states = [(r.pack_status, r.pack_error) for r in await relay.rows()]
    assert states == [("failed", "interrupted"), ("failed", "interrupted"), ("uploaded", None)]
    assert _packs_left() == []


async def test_list_reports_carries_pack_state(async_client, relay, db_session):
    db_session.add(BugReport(description="a", status="submitted", pack_status="uploaded", pack_bytes=1234))
    await db_session.commit()

    listed = (await async_client.get("/api/v1/bug-report/reports")).json()["reports"][0]

    assert listed["pack_status"] == "uploaded"
    assert listed["pack_bytes"] == 1234
    assert listed["pack_error"] is None
    assert listed["pack_retry_available"] is False


async def test_upload_build_never_takes_mqtt_and_follows_print_state_access(async_client, relay):
    await _submit(async_client, include_pack=True)
    await pack_uploader.join()

    assert relay.build_kwargs["purpose"] == "upload"
    assert "mqtt_printer_ids" not in relay.build_kwargs
    assert set(relay.build_kwargs) >= {"print_state_allowed", "print_state_scope"}
