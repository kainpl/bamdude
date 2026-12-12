"""A channel leaves the camera frame out of chosen events (upstream 9a6089400, #2877).

``photo_skip_events`` narrows ``attach_photo`` to some events. The frame is cleared once, at the top of
``_send_to_provider``, so the uploading channels and the ones that fetch a link (Home Assistant, Bark,
Gotify, Notify!, a Slack-format webhook) lose it together.
"""

import ast
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from backend.app.schemas.notification import NotificationProviderCreate, PhotoEvent
from backend.app.services import notification_service as notification_module
from backend.app.services.notification_service import NotificationService


def _provider(provider_type: str, config: dict, *, attach_photo=True, photo_skip_events=None):
    provider = MagicMock()
    provider.provider_type = provider_type
    provider.config = json.dumps(config)
    provider.quiet_hours_enabled = False
    provider.attach_photo = attach_photo
    provider.photo_skip_events = photo_skip_events
    provider.id = 1
    provider.name = provider_type
    return provider


@pytest.fixture
def service():
    return NotificationService()


def _events_sent_with_a_frame() -> set[str]:
    """The event types whose send passes ``image_data``, read from the sender's own source.

    ``on_print_complete`` names its event by the print's status: completed, failed or stopped.
    """
    tree = ast.parse(Path(notification_module.__file__).read_text(encoding="utf-8"))
    events: set[str] = set()
    for function in ast.walk(tree):
        if not isinstance(function, ast.AsyncFunctionDef) or not function.name.startswith("on_"):
            continue
        for node in ast.walk(function):
            if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "_send_to_providers"):
                continue
            if "image_data" not in {k.arg for k in node.keywords}:
                continue
            event = node.args[4] if len(node.args) > 4 else None
            if isinstance(event, ast.Constant):
                events.add(event.value)
            elif function.name == "on_print_complete":
                events |= {"print_complete", "print_failed", "print_stopped"}
            else:
                raise AssertionError(f"{function.name}: an event type this guard cannot read")
    return events


# The pause and resume senders take a frame, but nobody hands them one: they carry no photo to skip.
_FRAMELESS_CALLERS = {"on_print_pause": "print_paused", "on_print_resume": "print_resumed"}


def _calls_that_pass_a_frame(handler: str) -> list[str]:
    """Every call of ``notification_service.<handler>`` in the backend that hands it a frame."""
    found = []
    for path in Path(notification_module.__file__).parents[1].rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", "") == handler
                and "image_data" in {k.arg for k in node.keywords}
            ):
                found.append(f"{path.name}:{node.lineno}")
    return found


def test_the_skippable_events_are_the_events_sent_with_a_frame():
    for handler in _FRAMELESS_CALLERS:
        assert _calls_that_pass_a_frame(handler) == [], f"{handler} now carries a photo: add its event to PhotoEvent"
    assert set(PhotoEvent.__args__) == _events_sent_with_a_frame() - set(_FRAMELESS_CALLERS.values())


def test_an_unknown_event_is_refused():
    with pytest.raises(ValidationError):
        NotificationProviderCreate(
            name="n", provider_type="ntfy", config={"topic": "t"}, photo_skip_events=["print_progres"]
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("skip", [None, []])
async def test_nothing_skipped_keeps_the_frame(service, skip):
    provider = _provider("ntfy", {"topic": "t"}, photo_skip_events=skip)
    with patch.object(service, "_send_ntfy", new_callable=AsyncMock, return_value=(True, "OK")) as send:
        await service._send_to_provider(
            provider, "T", "B", db=AsyncMock(), image_data=b"jpeg", event_type="print_progress"
        )
    assert send.call_args.kwargs["image_data"] == b"jpeg"


@pytest.mark.asyncio
async def test_a_skipped_event_goes_out_without_the_frame(service):
    provider = _provider("ntfy", {"topic": "t"}, photo_skip_events=["print_progress", "print_start"])
    with patch.object(service, "_send_ntfy", new_callable=AsyncMock, return_value=(True, "OK")) as send:
        await service._send_to_provider(
            provider, "T", "B", db=AsyncMock(), image_data=b"jpeg", event_type="print_progress"
        )
    send.assert_awaited_once()
    assert send.call_args.kwargs["image_data"] is None


@pytest.mark.asyncio
async def test_an_event_not_skipped_keeps_its_frame(service):
    provider = _provider("ntfy", {"topic": "t"}, photo_skip_events=["print_progress"])
    with patch.object(service, "_send_ntfy", new_callable=AsyncMock, return_value=(True, "OK")) as send:
        await service._send_to_provider(
            provider, "T", "B", db=AsyncMock(), image_data=b"jpeg", event_type="print_complete"
        )
    assert send.call_args.kwargs["image_data"] == b"jpeg"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_type", "config", "sender"),
    [
        ("bark", {"device_key": "abc"}, "_send_bark"),
        ("gotify", {"server": "https://g.example", "app_token": "t"}, "_send_gotify"),
        ("homeassistant", {"service": "notify.mobile_app_x"}, "_send_homeassistant"),
        ("webhook", {"webhook_url": "http://hook.local", "payload_format": "slack"}, "_send_webhook"),
        ("notify", {"device_id": "IO12345678901234", "token": "t"}, "_send_notify"),
    ],
)
async def test_a_channel_that_fetches_a_link_gets_none_for_a_skipped_event(service, provider_type, config, sender):
    provider = _provider(provider_type, config, photo_skip_events=["print_progress"])
    with (
        patch.object(service, sender, new_callable=AsyncMock, return_value=(True, "OK")) as send,
        patch.object(service, "photo_link", wraps=service.photo_link) as link,
        patch(
            "backend.app.api.routes.settings.get_setting", new_callable=AsyncMock, return_value="https://farm.example"
        ),
    ):
        await service._send_to_provider(
            provider, "T", "B", db=AsyncMock(), image_data=b"jpeg", event_type="print_progress"
        )
    assert send.call_args.kwargs.get("image_url") is None
    # No copy of the frame is written for a channel that will not show it.
    assert all(call.args[1] is None for call in link.call_args_list)


@pytest.mark.asyncio
async def test_one_send_links_the_frame_only_where_it_is_not_skipped(service):
    keeps = _provider("bark", {"device_key": "abc"})
    skips = _provider("homeassistant", {"service": "notify.mobile_app_x"}, photo_skip_events=["print_progress"])
    keeps.id, skips.id = 1, 2
    with (
        patch.object(service, "_send_bark", new_callable=AsyncMock, return_value=(True, "OK")) as bark,
        patch.object(service, "_send_homeassistant", new_callable=AsyncMock, return_value=(True, "OK")) as ha,
        patch.object(service, "photo_link", new_callable=AsyncMock) as link,
    ):
        link.side_effect = lambda db, image_data, event_type, **kw: "https://farm.example/p.jpg" if image_data else None
        for provider in (keeps, skips):
            await service._send_to_provider(
                provider, "T", "B", db=AsyncMock(), image_data=b"jpeg", event_type="print_progress"
            )
    assert bark.call_args.kwargs["image_url"] == "https://farm.example/p.jpg"
    assert ha.call_args.kwargs["image_url"] is None


@pytest.mark.asyncio
async def test_attach_photo_off_still_wins(service):
    provider = _provider("ntfy", {"topic": "t"}, attach_photo=False, photo_skip_events=[])
    with patch.object(service, "_send_ntfy", new_callable=AsyncMock, return_value=(True, "OK")) as send:
        await service._send_to_provider(
            provider, "T", "B", db=AsyncMock(), image_data=b"jpeg", event_type="print_complete"
        )
    assert send.call_args.kwargs["image_data"] is None
